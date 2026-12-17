# db.py
import datetime
import logging
import math
import os

import asyncpg
import economy
from asyncpg.exceptions import UniqueViolationError


async def create_pool():
    """
    Initializes and returns an asyncpg connection pool using the Vercel Postgres URL,
    optimized for serverless environments to prevent idle connection resets.
    """
    database_url = os.getenv("POSTGRES_URL")
    if not database_url:
        raise ValueError("POSTGRES_URL environment variable is missing.")

    logging.info("Connecting to the database (Serverless Optimized)...")

    pool = await asyncpg.create_pool(
        dsn=database_url,
        min_size=0,           # Let the pool scale down to 0 idle connections
        max_size=10,          # Prevent opening too many simultaneous connections
        max_inactive_connection_lifetime=300, # Close locally after 5 mins of inactivity
        command_timeout=60    # Prevent any hanging queries
    )

    logging.info("Database connection established.")
    return pool

async def claim_daily_reward(pool, telegram_id: int, reward: int = 10) -> tuple[bool, str, int]:
    """Atomically claims daily reward if 24 hours have passed since last claim."""
    query = """
        UPDATE users
        SET currency = currency + $2,
            last_daily_claim = CURRENT_TIMESTAMP
        WHERE telegram_id = $1
          AND (last_daily_claim IS NULL OR last_daily_claim <= CURRENT_TIMESTAMP - INTERVAL '24 hours')
        RETURNING currency;
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, telegram_id, reward)
        if row:
            return True, "Recompensa resgatada com sucesso!", row["currency"]

        # Calculate time remaining
        user_row = await conn.fetchrow("SELECT last_daily_claim FROM users WHERE telegram_id = $1", telegram_id)
        if user_row and user_row["last_daily_claim"]:
            next_available = user_row["last_daily_claim"] + datetime.timedelta(hours=24)
            remaining = next_available - datetime.datetime.now(user_row["last_daily_claim"].tzinfo)
            hours, remainder = divmod(int(remaining.total_seconds()), 3600)
            minutes, _ = divmod(remainder, 60)
            return False, f"Você já coletou hoje. Volte em {hours}h {minutes}m.", 0
        return False, "Usuário não encontrado.", 0

async def redeem_coupon(pool, telegram_id: int, raw_code: str) -> tuple[bool, str, int]:
    """
    Atomically validates, redeems a coupon, and deposits credits.
    Supports repeatable use for specific whitelisted users.
    """
    code = raw_code.strip().upper()
    async with pool.acquire() as conn:
        async with conn.transaction():
            coupon = await conn.fetchrow("""
                SELECT
                    reward_credits,
                    max_uses,
                    current_uses,
                    expires_at,
                    is_active,
                    allow_repeat_redemptions,
                    allowed_user_ids
                FROM coupons
                WHERE code = $1
                FOR UPDATE;
            """, code)

            if not coupon or not coupon["is_active"]:
                return False, "Cupom inválido ou inativo.", 0

            # Check whitelist if configured
            allowed_ids = coupon["allowed_user_ids"]
            if allowed_ids is not None and telegram_id not in allowed_ids:
                return False, "Você não tem permissão para resgatar este cupom exclusivo.", 0

            # Check expiration
            if coupon["expires_at"] and coupon["expires_at"] < datetime.datetime.now(coupon["expires_at"].tzinfo):
                return False, "Este cupom já expirou.", 0

            # Check global max usage limit
            if coupon["max_uses"] is not None and coupon["current_uses"] >= coupon["max_uses"]:
                return False, "Este cupom atingiu o limite máximo de resgates globais.", 0

            # Record redemption if the coupon is single-use for this user
            if not coupon["allow_repeat_redemptions"]:
                try:
                    await conn.execute("""
                        INSERT INTO coupon_redemptions (coupon_code, telegram_id)
                        VALUES ($1, $2);
                    """, code, telegram_id)
                except UniqueViolationError:
                    return False, "Você já resgatou este cupom anteriormente.", 0
            else:
                # Still log the history without blocking duplicates
                await conn.execute("""
                    INSERT INTO coupon_redemptions (coupon_code, telegram_id)
                    VALUES ($1, $2)
                    ON CONFLICT (coupon_code, telegram_id) DO NOTHING;
                """, code, telegram_id)

            # Increment global uses (if tracked)
            await conn.execute("""
                UPDATE coupons SET current_uses = current_uses + 1 WHERE code = $1;
            """, code)

            # Deposit currency
            updated = await conn.fetchrow("""
                UPDATE users SET currency = currency + $1 WHERE telegram_id = $2 RETURNING currency;
            """, coupon["reward_credits"], telegram_id)

            return True, f"Cupom resgatado! +{coupon['reward_credits']} créditos.", updated["currency"]

async def get_active_editions(pool) -> list[dict]:
    """Retorna apenas edições ativas que tenham pelo menos um pacote disponível."""
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT e.edition_code, e.name
            FROM editions e
            WHERE e.is_active = 1
              AND EXISTS (
                  SELECT 1 FROM booster_configs b
                  WHERE b.is_active = 1
                    AND (b.is_standard = 1 OR b.target_edition = e.edition_code)
              )
            ORDER BY e.created_at DESC
        """)
        return [dict(r) for r in rows]

async def buy_and_open_booster(pool, telegram_id: int, edition_code: str, pack_key: str):
    """
    Atomically buys a pack using dynamic database configs. Uses fallback dusting if cards are missing.
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            # 1. Fetch pack config from the database
            pack_row = await conn.fetchrow("SELECT price, drop_config FROM booster_configs WHERE pack_code = $1", pack_key)
            if not pack_row:
                return "INVALID_PACK", 0, [], []

            cost = pack_row["price"]
            drop_config = pack_row["drop_config"]

            # 2. Check user balance & lock row
            user = await conn.fetchrow("SELECT currency FROM users WHERE telegram_id = $1 FOR UPDATE;", telegram_id)
            if not user or user["currency"] < cost:
                return "INSUFFICIENT_FUNDS", user["currency"] if user else 0, [], []

            # Deduct initial pack cost
            await conn.execute("UPDATE users SET currency = currency - $1 WHERE telegram_id = $2", cost, telegram_id)

            # 3. Roll RNG shopping list using the dynamic JSON
            shopping_list = economy.generate_shopping_list(drop_config)

            drawn_cards = []
            refunds = []
            total_refund_value = 0

            # 4. Pull cards one by one based on the shopping list
            for req in shopping_list:
                # Constrói a query base
                base_query = """
                    SELECT c.serial_code, c.image_path, c.telegram_file_id, c.tier, c.anomaly, c.finish, c.card_name, c.stats_json, c.aura, c.mint_batch
                    FROM cards c
                    JOIN print_runs pr ON c.print_run_id = pr.id
                    WHERE c.owner_id IS NULL
                        AND pr.edition_code = $1
                        AND UPPER(c.tier) = UPPER($2)
                        AND UPPER(c.finish) = UPPER($3)
                """

                # Prepara os argumentos
                args = [edition_code, req["tier"], req["finish"]]

                # Injeta a lógica de Anomalia dinamicamente
                if req.get("is_anomaly") and req.get("anomaly_grade") != "NONE":
                    allowed_anomalies = economy.ANOMALY_GRADES_MAP.get(req["anomaly_grade"], [])
                    # O asyncpg suporta passar arrays em PostgreSQL, por isso usamos ANY($4::text[])
                    base_query += " AND c.anomaly = ANY($4::text[])"
                    args.append(allowed_anomalies)
                else:
                    base_query += " AND c.anomaly = 'STANDARD'"

                # Finaliza a query com o seu sistema de tranca
                base_query += " ORDER BY RANDOM() LIMIT 1 FOR UPDATE SKIP LOCKED;"

                card_row = await conn.fetchrow(base_query, *args)

                if card_row:
                    # Claim the card
                    await conn.execute("UPDATE cards SET owner_id = $1 WHERE serial_code = $2", telegram_id, card_row["serial_code"])
                    drawn_cards.append(dict(card_row))
                else:
                    # Out of stock! Trigger fallback compensation
                    refund_val = economy.REFUND_VALUES[req["tier"]][req["finish"]]
                    total_refund_value += refund_val
                    refunds.append({
                        "tier": req["tier"],
                        "finish": req["finish"],
                        "value": refund_val
                    })

            # 5. Deposit fallback refunds if any cards were out of stock
            if total_refund_value > 0:
                await conn.execute("UPDATE users SET currency = currency + $1 WHERE telegram_id = $2", total_refund_value, telegram_id)

            # Return final state
            final_user = await conn.fetchrow("SELECT currency FROM users WHERE telegram_id = $1;", telegram_id)

            return "SUCCESS", final_user["currency"], drawn_cards, refunds


async def draw_booster_pack(pool, telegram_id: int, pack_size: int = 3):
    """
    Randomly selects unowned cards, assigns them to the user,
    and returns the card data for the Telegram handler.
    """
    query = """
        WITH selected_cards AS (
            SELECT serial_code
            FROM cards
            WHERE owner_id IS NULL
            ORDER BY RANDOM()
            LIMIT $2
        )
        UPDATE cards
        SET owner_id = $1
        WHERE serial_code IN (SELECT serial_code FROM selected_cards)
        RETURNING serial_code, telegram_file_id, image_path, tier, anomaly;
    """
    async with pool.acquire() as conn:
        return await conn.fetch(query, telegram_id, pack_size)

async def update_card_file_id(pool, serial_code: str, file_id: str):
    """
    Caches the Telegram file_id in the database after the first upload.
    """
    query = "UPDATE cards SET telegram_file_id = $1 WHERE serial_code = $2;"
    async with pool.acquire() as conn:
        await conn.execute(query, file_id, serial_code)

async def get_user_profile(pool, telegram_id: int):
    """
    Fetches the user's registration details and aggregated collection statistics.
    """
    query = """
            SELECT
                u.telegram_id, u.username, u.created_at, u.currency,
                COUNT(c.serial_code) AS total_cards,
                COUNT(CASE WHEN c.finish != 'REGULAR' THEN 1 END) AS special_foils,
                COALESCE(ROUND(AVG(c.aura)), 0) AS avg_aura,
                COALESCE(MAX(c.aura), 0) AS max_aura
            FROM users u
            LEFT JOIN cards c ON u.telegram_id = c.owner_id
            WHERE u.telegram_id = $1
            GROUP BY u.telegram_id, u.username, u.created_at, u.currency;
        """
    async with pool.acquire() as conn:
        return await conn.fetchrow(query, telegram_id)

async def get_user_collections(pool, telegram_id: int):
    """
    Step 1: Fetches editions owned by the user, ordered by card count.
    """
    query = """
        SELECT
            pr.edition_code,
            ed.name AS edition_name,
            COUNT(c.serial_code) AS card_count
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        JOIN editions ed ON pr.edition_code = ed.edition_code
        WHERE c.owner_id = $1
        GROUP BY pr.edition_code, ed.name
        ORDER BY card_count DESC;
    """
    async with pool.acquire() as conn:
        return await conn.fetch(query, telegram_id)

async def get_collection_filter_counts(pool, telegram_id: int, edition_code: str):
    """
    Step 2: Fetches counts for finishes and aura buckets within a specific edition.
    """
    query = """
        SELECT
            COUNT(CASE WHEN finish = 'REGULAR' THEN 1 END) AS count_reg,
            COUNT(CASE WHEN finish != 'REGULAR' THEN 1 END) AS count_special,
            COUNT(CASE WHEN aura >= 80 THEN 1 END) AS count_tier_s,
            COUNT(CASE WHEN aura >= 65 AND aura < 80 THEN 1 END) AS count_tier_a,
            COUNT(CASE WHEN aura >= 50 AND aura < 65 THEN 1 END) AS count_tier_b,
            COUNT(CASE WHEN aura < 50 THEN 1 END) AS count_tier_c
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        WHERE c.owner_id = $1 AND pr.edition_code = $2;
    """
    async with pool.acquire() as conn:
        return await conn.fetchrow(query, telegram_id, edition_code)

async def get_user_album_by_edition(pool, telegram_id: int, edition_code: str):
    """Busca as cartas base (print runs) que o usuário possui de uma edição, contando as cópias."""
    query = """
        SELECT pr.id AS print_run_id, pr.card_number_str, pr.base_noun, COUNT(c.serial_code) as total_copies
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        WHERE c.owner_id = $1 AND pr.edition_code = $2
        GROUP BY pr.id, pr.card_number_str, pr.base_noun
        ORDER BY pr.card_number_str ASC;
    """
    async with pool.acquire() as conn:
        records = await conn.fetch(query, telegram_id, edition_code)
        return [dict(r) for r in records]


async def invalidate_decks_on_card_loss(pool, serial_code: str) -> None:
    """
    Marks a deck as invalid if a card inside it is traded or burned.
    This prevents players from entering battles with missing cards.
    """
    query = """
        UPDATE decks
        SET is_valid = FALSE
        WHERE id IN (
            SELECT deck_id
            FROM deck_cards
            WHERE serial_code = $1
        );
    """
    async with pool.acquire() as conn:
        await conn.execute(query, serial_code)


async def validate_and_save_deck(pool, owner_id: int, format_tier: str, serial_codes: list[str]) -> tuple[bool, str]:
    if len(serial_codes) != 5:
        return False, "O deck precisa de exatamente 5 cartas."

    # Limites de Aura por formato
    aura_limits = {
        "MASTERS_100": 100,
        "MASTERS_250": 250,
        "MASTERS_500": 500,
        "FREE_FOR_ALL": 9999
    }
    limit = aura_limits.get(format_tier, 9999)

    query = """
        SELECT c.serial_code, c.aura, pr.base_noun, c.tier
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        WHERE c.serial_code = ANY($1) AND c.owner_id = $2
    """
    async with pool.acquire() as conn:
        cards = await conn.fetch(query, serial_codes, owner_id)

        if len(cards) != 5:
            return False, "Erro: Algumas cartas não foram encontradas ou não pertencem ao seu inventário."

        # 1. Validação de Aura Total
        total_aura = sum(c['aura'] for c in cards)
        if total_aura > limit:
            return False, f"Aura excedida! O formato {format_tier} permite {limit}, mas o deck tem {total_aura}."

        # 2. Regra Singleton para Anomalias (Monolitos, Gêmeas, Quads, Vazio)
        # Adaptar a verificação da string conforme os 'tiers' que usa na base de dados
        anomaly_names = set()
        for c in cards:
            is_anomaly = any(keyword in str(c['tier']).upper() for keyword in ["MONOLITO", "SINGULARIDADE", "QUAD", "VAZIO"])
            if is_anomaly:
                if c['base_noun'] in anomaly_names:
                    return False, f"Regra Singleton: Só pode ter uma cópia de '{c['base_noun']}' no deck."
                anomaly_names.add(c['base_noun'])

        # 3. Gravar na Base de Dados (Upsert do deck e Insert das cartas)
        async with conn.transaction():
            deck_query = """
                INSERT INTO decks (owner_id, format_tier, is_valid)
                VALUES ($1, $2, TRUE)
                ON CONFLICT (owner_id, format_tier)
                DO UPDATE SET is_valid = TRUE, created_at = CURRENT_TIMESTAMP
                RETURNING id;
            """
            deck_id = await conn.fetchval(deck_query, owner_id, format_tier)

            # Limpar seleção anterior e inserir a nova
            await conn.execute("DELETE FROM deck_cards WHERE deck_id = $1", deck_id)

            insert_cards_query = "INSERT INTO deck_cards (deck_id, serial_code) VALUES ($1, $2)"
            # Executemany para inserir todas de uma vez
            await conn.executemany(insert_cards_query, [(deck_id, code) for code in serial_codes])

    return True, f"Deck {format_tier} guardado com sucesso! (Aura: {total_aura}/{limit})"


async def get_random_owned_card(db_pool, user_id: int) -> dict | None:
    """Busca uma carta aleatória que pertença ao jogador."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT c.*, pr.edition_code
            FROM cards c
            JOIN print_runs pr ON c.print_run_id = pr.id
            WHERE c.owner_id = $1
            ORDER BY RANDOM()
            LIMIT 1
        """, user_id)

        return dict(row) if row else None

async def get_collection_cards(pool, telegram_id: int, edition_code: str, filter_mode: str, filter_val: str, page: int = 0, page_size: int = 8):
    """
    Step 3: Fetches cards (name, aura, serial) filtered by category or aura range.
    """
    offset = page * page_size
    params = [telegram_id, edition_code]
    where_extra = ""

    if filter_mode == "category":
        if filter_val == "regular":
            where_extra = " AND c.finish = 'REGULAR'"
        elif filter_val == "special":
            where_extra = " AND c.finish != 'REGULAR'"
    elif filter_mode == "aura":
        if filter_val == "S":
            where_extra = " AND c.aura >= 80"
        elif filter_val == "A":
            where_extra = " AND c.aura >= 65 AND c.aura < 80"
        elif filter_val == "B":
            where_extra = " AND c.aura >= 50 AND c.aura < 65"
        elif filter_val == "C":
            where_extra = " AND c.aura < 50"

    count_query = f"""
        SELECT COUNT(c.serial_code)
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        WHERE c.owner_id = $1 AND pr.edition_code = $2 {where_extra};
    """

    list_query = f"""
        SELECT c.serial_code, c.card_name, c.aura
        FROM cards c
        JOIN print_runs pr ON c.print_run_id = pr.id
        WHERE c.owner_id = $1 AND pr.edition_code = $2 {where_extra}
        ORDER BY c.aura DESC, c.minted_at DESC
        LIMIT {page_size} OFFSET {offset};
    """

    async with pool.acquire() as conn:
        total = await conn.fetchval(count_query, *params)
        rows = await conn.fetch(list_query, *params)
        return total, [dict(r) for r in rows]

async def get_card_for_inspection(pool, telegram_id: int, serial_code: str):
    """Fetches full card details to send upon inspection click."""
    query = """
        SELECT serial_code, image_path, telegram_file_id, tier, anomaly, finish, card_name, stats_json, aura, mint_batch
        FROM cards
        WHERE serial_code = $1 AND owner_id = $2;
    """
    async with pool.acquire() as conn:
        return await conn.fetchrow(query, serial_code, telegram_id)
