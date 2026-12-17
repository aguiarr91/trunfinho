# keyboards.py
import math

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


def get_main_hub_keyboard() -> ReplyKeyboardMarkup:
    """Bottom persistent menu."""
    keyboard = [
        [KeyboardButton(text="📦 Abrir Booster")],
        [KeyboardButton(text="🎁 Check-in Diário"), KeyboardButton(text="🎟️ Inserir Cupom")],
        [KeyboardButton(text="👤 Meu Perfil"), KeyboardButton(text="🎒 Meu Inventário")],
        [KeyboardButton(text="🎲 Sortear Carta"), KeyboardButton(text="🏆 Ranking")],
        [KeyboardButton(text="⚔️ Montar Deck"), KeyboardButton(text="👾 Modo Boss")]
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

def get_editions_keyboard(editions: list[dict], page: int = 0, per_page: int = 5) -> InlineKeyboardMarkup:
    keyboard = []

    # Cálculos de paginação
    total_pages = max(1, (len(editions) + per_page - 1) // per_page)
    start_idx = page * per_page
    end_idx = start_idx + per_page

    # 1. Botões das Edições (Apenas as da página atual)
    for ed in editions[start_idx:end_idx]:
        btn_text = f"🎴 {ed['name']} ({ed['edition_code']})"
        cb_data = f"buy_ed:{ed['edition_code']}"
        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=cb_data)])

    # 2. Linha de Navegação (Páginas)
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Anterior", callback_data=f"ed_page:{page - 1}"))

    if total_pages > 1:
        # Botão decorativo mostrando a página atual (não faz nada ao clicar)
        nav_row.append(InlineKeyboardButton(text=f"Pág {page + 1}/{total_pages}", callback_data="ignore"))

    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="Próxima ▶️", callback_data=f"ed_page:{page + 1}"))

    if nav_row:
        keyboard.append(nav_row)

    # 3. Rodapé
    keyboard.append([InlineKeyboardButton(text="🏠 Voltar ao Hub", callback_data="hub_home")])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

async def get_booster_tier_keyboard(edition_code: str, db_pool) -> InlineKeyboardMarkup:
    keyboard = []

    # Busca os pacotes que estão ativos E que sejam globais (is_standard=1)
    # OU específicos para a edição clicada (target_edition)
    async with db_pool.acquire() as conn:
        # Se estiver usando asyncpg (PostgreSQL):
        rows = await conn.fetch("""
            SELECT pack_code, display_name, price
            FROM booster_configs
            WHERE is_active = 1
              AND (is_standard = 1 OR target_edition = $1)
            ORDER BY price ASC
        """, edition_code)

    # Cria os botões dinamicamente com base no banco de dados
    for row in rows:
        pack_code = row["pack_code"]
        name = row["display_name"]
        price = row["price"]

        btn_text = f"📦 {name} • {price} Créditos"
        # O callback_data manterá o formato exato que o seu bot já espera
        cb_data = f"buy_pack:{edition_code}:{pack_code}"

        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=cb_data)])

    # Adiciona a linha de navegação no final
    keyboard.append([
        InlineKeyboardButton(text="◀️ Edições", callback_data="open_booster_menu"),
        InlineKeyboardButton(text="🏠 Hub", callback_data="hub_home")
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_booster_nav_keyboard(pack_id: str, current_idx: int, total: int) -> InlineKeyboardMarkup:
    """Inline pagination controls to navigate pulled cards without chat spam."""
    buttons = []

    # Previous button
    if current_idx > 0:
        buttons.append(InlineKeyboardButton(text="◀️ Anterior", callback_data=f"bpack:{pack_id}:{current_idx - 1}"))

    # Counter display
    buttons.append(InlineKeyboardButton(text=f"{current_idx + 1}/{total}", callback_data="noop"))

    # Next button
    if current_idx < total - 1:
        buttons.append(InlineKeyboardButton(text="Próxima ▶️", callback_data=f"bpack:{pack_id}:{current_idx + 1}"))

    # Done / Dismiss button (closes the reveal message)
    keyboard = [buttons, [InlineKeyboardButton(text="✅ Guardar no Inventário", callback_data=f"bpack_finish:{pack_id}")]]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_hub_return_keyboard() -> InlineKeyboardMarkup:
    """Inline button appended to screens."""
    keyboard = [
        [InlineKeyboardButton(text="🏠 Voltar ao Hub", callback_data="hub_home")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_collections_keyboard(collections: list) -> InlineKeyboardMarkup:
    """Step 1: Shows owned collections (10 max per view)."""
    buttons = []
    for col in collections[:10]:
        buttons.append([
            InlineKeyboardButton(
                text=f"🎴 {col['edition_name']} ({col['card_count']} cartas)",
                callback_data=f"inv_ed:{col['edition_code']}"
            )
        ])
    buttons.append([InlineKeyboardButton(text="🏠 Voltar ao Hub", callback_data="hub_home")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_collection_filter_choice_keyboard(edition_code: str) -> InlineKeyboardMarkup:
    """Step 2: User chooses sorting by Category or by Aura."""
    keyboard = [
            [InlineKeyboardButton(text="🏷️ Por Categoria / Acabamento", callback_data=f"inv_mode:{edition_code}:cat")],
            [InlineKeyboardButton(text="⚡ Por Faixa de Aura", callback_data=f"inv_mode:{edition_code}:aura")],
            [
                InlineKeyboardButton(text="◀️ Voltar", callback_data="inv_start"),
                InlineKeyboardButton(text="🏠 Hub", callback_data="hub_home")
            ]
        ]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)





def get_subfilter_keyboard(edition_code: str, mode: str, counts: dict) -> InlineKeyboardMarkup:
    """Step 2.5: Sub-options for the chosen filter mode."""
    buttons = []
    if mode == "cat":
        buttons.append([InlineKeyboardButton(text=f"✨ Especiais / Holo ({counts['count_special']})", callback_data=f"inv_show:{edition_code}:category:special:0")])
        buttons.append([InlineKeyboardButton(text=f"📄 Regulares ({counts['count_reg']})", callback_data=f"inv_show:{edition_code}:category:regular:0")])
    elif mode == "aura":
        buttons.append([InlineKeyboardButton(text=f"👑 Rank S (80+) • {counts['count_tier_s']} cartas", callback_data=f"inv_show:{edition_code}:aura:S:0")])
        buttons.append([InlineKeyboardButton(text=f"🔥 Rank A (65-79) • {counts['count_tier_a']} cartas", callback_data=f"inv_show:{edition_code}:aura:A:0")])
        buttons.append([InlineKeyboardButton(text=f"⚔️ Rank B (50-64) • {counts['count_tier_b']} cartas", callback_data=f"inv_show:{edition_code}:aura:B:0")])
        buttons.append([InlineKeyboardButton(text=f"🛡️ Rank C (<50) • {counts['count_tier_c']} cartas", callback_data=f"inv_show:{edition_code}:aura:C:0")])

    buttons.append([
        InlineKeyboardButton(text="◀️ Voltar", callback_data=f"inv_ed:{edition_code}"),
        InlineKeyboardButton(text="🏠 Hub", callback_data="hub_home")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_cards_list_keyboard(edition_code: str, mode: str, val: str, page: int, total_items: int, cards: list, page_size: int = 8) -> InlineKeyboardMarkup:
    """Passo 3: Lista de cartas com atalho direto para o Hub."""
    total_pages = max(1, math.ceil(total_items / page_size))
    buttons = []

    if cards:
        inspect_row = []
        for i, card in enumerate(cards, start=1):
            serial = card["serial_code"]
            inspect_row.append(InlineKeyboardButton(text=f"[{i}]", callback_data=f"inv_inspect:{serial}"))
            if len(inspect_row) == 4:
                buttons.append(inspect_row)
                inspect_row = []
        if inspect_row:
            buttons.append(inspect_row)

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Anterior", callback_data=f"inv_show:{edition_code}:{mode}:{val}:{page - 1}"))
    nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="Próxima ▶️", callback_data=f"inv_show:{edition_code}:{mode}:{val}:{page + 1}"))
    buttons.append(nav_row)

    buttons.append([
        InlineKeyboardButton(text="◀️ Filtros", callback_data=f"inv_mode:{edition_code}:{mode}"),
        InlineKeyboardButton(text="🏠 Hub", callback_data="hub_home")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_booster_summary_keyboard(edition_code: str, pack_key: str) -> InlineKeyboardMarkup:
    """Provides a button to immediately buy another pack of the same type."""
    keyboard = [
        [InlineKeyboardButton(text="📦 Abrir Outro", callback_data=f"buy_pack:{edition_code}:{pack_key}")],
        [InlineKeyboardButton(text="🏠 Voltar ao Hub", callback_data="hub_home")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_inventory_album_keyboard(album_data: list, edition_code: str, page: int = 0) -> InlineKeyboardMarkup:
    PAGE_SIZE = 10
    total_items = len(album_data)
    max_pages = (total_items + PAGE_SIZE - 1) // PAGE_SIZE

    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    current_page_items = album_data[start_idx:end_idx]

    keyboard = []

    # Adiciona os botões das cartas
    for item in current_page_items:
        btn_text = f"[{item['card_number_str']}] {item['base_noun']} ({item['total_copies']}x)"
        # Passamos o print_run_id adiante
        cb_data = f"inv_pr:{item['print_run_id']}"
        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=cb_data)])

    # Adiciona controles de paginação se necessário
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="◀️ Anterior", callback_data=f"inv_album:{edition_code}:{page-1}"))
    if page < max_pages - 1:
        nav_buttons.append(InlineKeyboardButton(text="Próxima ▶️", callback_data=f"inv_album:{edition_code}:{page+1}"))

    if nav_buttons:
        keyboard.append(nav_buttons)

    # Botão de voltar para a lista de edições
    keyboard.append([InlineKeyboardButton(text="◀️ Voltar", callback_data="open_inventory")])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_inventory_filter_keyboard(print_run_id: str) -> InlineKeyboardMarkup:
    """O menu que pergunta como organizar as cópias daquela carta específica."""
    keyboard = [
        [InlineKeyboardButton(text="🎨 Por Acabamento", callback_data=f"inv_filter:finish:{print_run_id}")],
        [InlineKeyboardButton(text="⚡ Por Faixa de Aura", callback_data=f"inv_filter:aura:{print_run_id}")],
        [InlineKeyboardButton(text="◀️ Voltar ao Álbum", callback_data="open_inventory")] # O ideal aqui seria voltar para a edição exata
    ]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)




def get_deck_format_keyboard() -> InlineKeyboardMarkup:
    """Menu para escolher a categoria de Aura do deck."""
    keyboard = [
        [InlineKeyboardButton(text="🏆 Masters 100 (Aura Máx: 100)", callback_data="deck_fmt:MASTERS_100")],
        [InlineKeyboardButton(text="⚔️ Masters 250 (Aura Máx: 250)", callback_data="deck_fmt:MASTERS_250")],
        [InlineKeyboardButton(text="🛡️ Masters 500 (Aura Máx: 500)", callback_data="deck_fmt:MASTERS_500")],
        [InlineKeyboardButton(text="🔥 Free For All (Sem Limite)", callback_data="deck_fmt:FREE_FOR_ALL")],
        [InlineKeyboardButton(text="◀️ Voltar", callback_data="hub_home")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_deck_builder_nav_keyboard(selected_count: int, max_count: int = 5) -> InlineKeyboardMarkup:
    """Barra inferior para o modo de construção de deck."""
    keyboard = []

    # Botão de Salvar só aparece se tiver exatamente 5 cartas
    if selected_count == max_count:
        keyboard.append([InlineKeyboardButton(text="✅ Guardar Deck", callback_data="deck_save")])
    else:
        keyboard.append([InlineKeyboardButton(text=f"⏳ Faltam {max_count - selected_count} cartas...", callback_data="deck_ignore")])

    keyboard.append([InlineKeyboardButton(text="❌ Cancelar Construção", callback_data="hub_home")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)
