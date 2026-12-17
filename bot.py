# bot.py
import asyncio
import json
import logging
import os
import random

from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
)
from db import (
    buy_and_open_booster,
    claim_daily_reward,
    create_pool,
    get_active_editions,
    get_card_for_inspection,
    get_collection_cards,
    get_collection_filter_counts,
    get_random_owned_card,
    get_user_album_by_edition,
    get_user_collections,
    get_user_profile,
    redeem_coupon,
    validate_and_save_deck,
)
from dotenv import load_dotenv
from keyboards import (
    get_booster_nav_keyboard,
    get_booster_summary_keyboard,
    get_booster_tier_keyboard,
    get_cards_list_keyboard,
    get_collections_keyboard,
    get_deck_builder_nav_keyboard,
    get_deck_format_keyboard,
    get_editions_keyboard,
    get_hub_return_keyboard,
    get_inventory_album_keyboard,
    get_inventory_filter_keyboard,
    get_main_hub_keyboard,
    get_subfilter_keyboard,
)


class CouponStates(StatesGroup):
    waiting_for_code = State()

class DeckBuilderStates(StatesGroup):
    selecting_cards = State()

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
DUMP_CHAT_ID = os.getenv("DUMP_CHAT_ID")
BASE_DIR = os.getenv("BASE_DIR", "/home/mirtes/trunfinho_local")
LOCAL_CARDS_DIR = os.path.join(BASE_DIR, "images")

if not BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN is missing in the .env file.")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Ephemeral storage for active opening sessions: {pack_id: [card_dict, ...]}
ACTIVE_PACKS = {}
ACTIVE_MENU_MSG = {}       # {user_id: message_id}
ACTIVE_INSPECTION_MSG = {} # {user_id: message_id}
# Stores the prompt message ID to delete it when the user responds
ACTIVE_PROMPT_MSG = {}     # {user_id: message_id}
ACTIVE_BOOSTER_MSGS = {}

async def clear_booster_cards(user_id: int):
    """Deletes all card document messages sent during the booster reveal."""
    msg_ids = ACTIVE_BOOSTER_MSGS.pop(user_id, [])
    if msg_ids:
        try:
            # delete_messages bulk-deletes up to 100 messages at once
            await bot.delete_messages(chat_id=user_id, message_ids=msg_ids)
        except Exception:
            for m_id in msg_ids:
                try:
                    await bot.delete_message(chat_id=user_id, message_id=m_id)
                except Exception:
                    pass


async def clear_chat_interface(user_id: int):
    """Purges active menus, open card previews, and revealed booster cards."""
    # 1. Clear booster cards
    await clear_booster_cards(user_id)

    # 2. Clear single inspection preview
    insp_id = ACTIVE_INSPECTION_MSG.pop(user_id, None)
    if insp_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=insp_id)
        except Exception:
            pass

    # 3. Clear menu banner
    menu_id = ACTIVE_MENU_MSG.pop(user_id, None)
    if menu_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=menu_id)
        except Exception:
            pass

async def clear_user_inspection(user_id: int):
    """Deletes any currently visible single-card preview for this user."""
    msg_id = ACTIVE_INSPECTION_MSG.pop(user_id, None)
    if msg_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=msg_id)
        except Exception:
            pass

async def clear_user_menu(user_id: int):
    """Deletes the previous menu message if replacing it with a new flow."""
    msg_id = ACTIVE_MENU_MSG.pop(user_id, None)
    if msg_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=msg_id)
        except Exception:
            pass


def make_stat_bar(val: int, max_val: int = 100, length: int = 10) -> str:
    """Renders a fixed-width Unicode progress bar."""
    filled = int(round((val / max_val) * length))
    filled = max(0, min(length, filled))
    return "█" * filled + "░" * (length - filled)

def get_batch_name(batch_num: int) -> str:
    """Converts the mint batch integer to its named or ordinal representation."""
    if batch_num == 1:
        return "Genesis"
    elif batch_num == 2:
        return "Alpha"
    elif batch_num == 3:
        return "Beta"

    # Calculate ordinal suffix for 4+
    if 11 <= (batch_num % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(batch_num % 10, "th")

    return f"{batch_num}{suffix}"

def format_card_caption(card: dict) -> str:
    """Constructs the standard HTML caption for a card."""
    stats_raw = card["stats_json"]
    stats = json.loads(stats_raw) if isinstance(stats_raw, str) else stats_raw

    finish_map = {
        "REGULAR": "Regular",
        "METALLIC_APEX": "Metallic Apex",
        "COSMIC_HOLO": "Cosmic Holo",
        "APEX_HOLO": "Apex Holo",
    }
    finish_friendly = finish_map.get(card["finish"], card["finish"].replace("_", " ").title())
    tier_friendly = card["tier"].replace("_", " ").title()

    try:
        batch_num = int(card.get("mint_batch", 1))
    except (ValueError, TypeError):
        batch_num = 1

    batch_name = get_batch_name(batch_num)

    mass = stats.get("massa", 0)
    chaos = stats.get("caos", 0)
    charisma = stats.get("carisma", 0)
    durability = stats.get("durabilidade", 0)
    aura = card.get("aura", 0)

    b_mass = make_stat_bar(mass)
    b_chaos = make_stat_bar(chaos)
    b_car = make_stat_bar(charisma)
    b_dur = make_stat_bar(durability)

    return (
        f"<b>{card['card_name']}</b>\n"
        f"<i>{tier_friendly} • {finish_friendly} • {batch_name}</i>\n\n"
        f"<code>───── ◈ [{aura:02d}] ◈ ─────</code>\n"
        f"<code>MASSA: {b_mass} {mass:>3}</code>\n"
        f"<code>CAOS : {b_chaos} {chaos:>3}</code>\n"
        f"<code>CHAR : {b_car} {charisma:>3}</code>\n"
        f"<code>DURAB: {b_dur} {durability:>3}</code>\n\n"
        f"🆔 <code>{card['serial_code']}</code>"
    )


# O estado agora guarda: {'selected': set(), 'current_view': 'editions', 'target_ed': None, 'target_card': None, 'page': 0}
draft_sessions = {}

# --- FUNÇÕES CONSTRUTORAS DE TECLADO ---

def get_draft_editions_keyboard(inventory: list, selected: set) -> InlineKeyboardMarkup:
    """NÍVEL 1: Lista as Edições disponíveis no inventário."""
    editions = set(card['edition_code'] for card in inventory)
    keyboard = []

    for ed in sorted(editions):
        # Conta quantas cartas DESSA edição estão no deck
        count_in_deck = sum(1 for card in inventory if card['serial_code'] in selected and card['edition_code'] == ed)
        btn_text = f"📦 {ed} EDIÇÃO ({count_in_deck} no Deck)"
        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=f"draft_nav:ed:{ed}")])

    # Botão de confirmação global
    if len(selected) == 9:
        keyboard.append([InlineKeyboardButton(text="⚔️ CONFIRMAR ESQUADRÃO ⚔️", callback_data="draft_start_battle")])
    else:
        keyboard.append([InlineKeyboardButton(text=f"Faltam {9 - len(selected)} cartas", callback_data="draft_ignore")])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_draft_archetypes_keyboard(inventory: list, selected: set, edition: str) -> InlineKeyboardMarkup:
    """NÍVEL 2: Lista os Arquétipos de uma Edição específica."""
    cards_in_ed = [c for c in inventory if c['edition_code'] == edition]
    archetypes = set(c['base_noun'] for c in cards_in_ed)
    keyboard = []

    for arch in sorted(archetypes):
        count_in_deck = sum(1 for c in cards_in_ed if c['serial_code'] in selected and c['base_noun'] == arch)
        btn_text = f"🃏 {arch} ({count_in_deck} no Deck)"
        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=f"draft_nav:arch:{edition}:{arch}")])

    if len(selected) == 9:
            keyboard.append([InlineKeyboardButton(text="⚔️ CONFIRMAR ESQUADRÃO ⚔️", callback_data="draft_start_battle")])
    else:
            keyboard.append([InlineKeyboardButton(text=f"Faltam {9 - len(selected)} cartas", callback_data="draft_ignore")])

    keyboard.append([InlineKeyboardButton(text="⬅️ Voltar às Edições", callback_data="draft_nav:home")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_draft_cards_keyboard(inventory: list, selected: set, edition: str, archetype: str, page: int = 0) -> InlineKeyboardMarkup:
    """NÍVEL 3: Lista as Cartas (com paginação) de um Arquétipo."""
    cards = sorted([c for c in inventory if c['edition_code'] == edition and c['base_noun'] == archetype],
                   key=lambda x: x['aura'], reverse=True)

    keyboard = []
    items_per_page = 5
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_page_cards = cards[start_idx:end_idx]

    for card in current_page_cards:
        serial = card["serial_code"]
        icon = "✅" if serial in selected else "🔲"
        btn_text = f"{icon} {card['card_name']} (Aura: {card['aura']})"
        keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=f"draft_toggle:{serial}")])

    # Paginação
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Ant.", callback_data=f"draft_page:{page - 1}"))
    if end_idx < len(cards):
        nav_buttons.append(InlineKeyboardButton(text="Próx. ➡️", callback_data=f"draft_page:{page + 1}"))
    if nav_buttons:
        keyboard.append(nav_buttons)

    if len(selected) == 9:
            keyboard.append([InlineKeyboardButton(text="⚔️ CONFIRMAR ESQUADRÃO ⚔️", callback_data="draft_start_battle")])
    else:
            keyboard.append([InlineKeyboardButton(text=f"Faltam {9 - len(selected)} cartas", callback_data="draft_ignore")])

    keyboard.append([InlineKeyboardButton(text=f"⬅️ Voltar a {edition}", callback_data=f"draft_nav:ed:{edition}")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


# --- OS GATILHOS DO TELEGRAM ---

@dp.message(F.text == "👾 Modo Boss")
@dp.message(Command("boss"))
async def enter_boss_lobby(message: types.Message, db_pool):
    user_id = message.from_user.id

    # Cria o estado inicial
    draft_sessions[user_id] = {
        'selected': set(), 'view': 'editions', 'ed': None, 'arch': None, 'page': 0
    }

    async with db_pool.acquire() as conn:
        records = await conn.fetch("""
            SELECT c.serial_code, c.card_name, c.aura, c.tier, pr.base_noun, pr.edition_code
            FROM cards c
            JOIN print_runs pr ON c.print_run_id = pr.id
            WHERE c.owner_id = $1
        """, user_id)

    inventory = [dict(r) for r in records]

    if len(inventory) < 9:
        await message.answer(f"⚠️ <b>Recursos Insuficientes!</b>\nVocê precisa de pelo menos 9 cartas.")
        return

    await message.answer(
        "👾 <b>SANTUÁRIO DO BOSS</b> 👾\n\nNavegue pela sua coleção e selecione <b>9 cartas</b>.",
        parse_mode="HTML",
        reply_markup=get_draft_editions_keyboard(inventory, draft_sessions[user_id]['selected'])
    )

@dp.callback_query(F.data == "draft_ignore")
async def draft_ignore_callback(callback: types.CallbackQuery):
    await callback.answer("Navegue pelas suas cartas e clique nelas para adicionar ao esquadrão.")

# Gatilho de Navegação (Descer e Subir menus)
@dp.callback_query(F.data.startswith("draft_nav:"))
async def nav_draft_menu(callback: types.CallbackQuery, db_pool):
    user_id = callback.from_user.id
    parts = callback.data.split(":")
    action = parts[1]

    state = draft_sessions.get(user_id)
    if not state: return

    async with db_pool.acquire() as conn:
        records = await conn.fetch("SELECT c.serial_code, c.card_name, c.aura, pr.base_noun, pr.edition_code FROM cards c JOIN print_runs pr ON c.print_run_id = pr.id WHERE c.owner_id = $1", user_id)
    inventory = [dict(r) for r in records]

    if action == "home":
        state['view'] = 'editions'
        kb = get_draft_editions_keyboard(inventory, state['selected'])
    elif action == "ed":
        state['view'] = 'archetypes'
        state['ed'] = parts[2]
        kb = get_draft_archetypes_keyboard(inventory, state['selected'], state['ed'])
    elif action == "arch":
        state['view'] = 'cards'
        state['ed'] = parts[2]
        state['arch'] = parts[3]
        state['page'] = 0
        kb = get_draft_cards_keyboard(inventory, state['selected'], state['ed'], state['arch'], state['page'])

    await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()

# Gatilho de Seleção de Carta (Liga/Desliga o Checkbox)
@dp.callback_query(F.data.startswith("draft_toggle:"))
async def toggle_draft_card(callback: types.CallbackQuery, db_pool):
    user_id = callback.from_user.id
    serial = callback.data.split(":")[1]

    state = draft_sessions.get(user_id)
    if not state: return

    selected = state['selected']
    if serial in selected:
        selected.remove(serial)
    else:
        if len(selected) < 9:
            selected.add(serial)
        else:
            await callback.answer("Limite de 9 cartas atingido!", show_alert=True)
            return

    # Reconstrói a vista atual (Nível 3)
    async with db_pool.acquire() as conn:
        records = await conn.fetch("SELECT c.serial_code, c.card_name, c.aura, pr.base_noun, pr.edition_code FROM cards c JOIN print_runs pr ON c.print_run_id = pr.id WHERE c.owner_id = $1", user_id)
    inventory = [dict(r) for r in records]

    kb = get_draft_cards_keyboard(inventory, selected, state['ed'], state['arch'], state['page'])
    await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()

# Gatilho de Paginação do Nível 3
@dp.callback_query(F.data.startswith("draft_page:"))
async def page_draft_menu(callback: types.CallbackQuery, db_pool):
    user_id = callback.from_user.id
    state = draft_sessions.get(user_id)
    if not state: return

    state['page'] = int(callback.data.split(":")[1])

    async with db_pool.acquire() as conn:
        records = await conn.fetch("SELECT c.serial_code, c.card_name, c.aura, pr.base_noun, pr.edition_code FROM cards c JOIN print_runs pr ON c.print_run_id = pr.id WHERE c.owner_id = $1", user_id)
    inventory = [dict(r) for r in records]

    kb = get_draft_cards_keyboard(inventory, state['selected'], state['ed'], state['arch'], state['page'])
    await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()


def resolve_card_media(card: dict) -> tuple[str | FSInputFile, bool]:
    """
    Returns the media descriptor and whether it is a local file needing upload.
    Tuple format: (media_source, is_local_file)
    """
    if card.get("telegram_file_id"):
        return card["telegram_file_id"], False

    local_path = os.path.join(LOCAL_CARDS_DIR, card["image_path"])
    return FSInputFile(local_path), True

@dp.callback_query(F.data == "draft_start_battle")
async def start_boss_battle(callback: types.CallbackQuery, db_pool):
    user_id = callback.from_user.id
    state = draft_sessions.get(user_id)

    if not state or len(state['selected']) != 9:
        await callback.answer("Selecione exatamente 9 cartas!", show_alert=True)
        return

    selected_serials = list(state['selected'])

    # 1. Busca um Boss aleatório do catálogo que seja Nível 1
    async with db_pool.acquire() as conn:
        boss_record = await conn.fetchrow("""
            SELECT boss_id, level, boss_name, stats_json, aura, image_path
            FROM boss_catalog
            WHERE level = 1 AND is_active = TRUE
            ORDER BY RANDOM() LIMIT 1
        """)

    if not boss_record:
        await callback.answer("Nenhum Boss de Nível 1 disponível no servidor!", show_alert=True)
        return

    # 2. Prepara os dados para a arena
    boss_state = {
        "id": boss_record["boss_id"],
        "name": boss_record["boss_name"],
        "level": boss_record["level"],
        "stats": json.loads(boss_record["stats_json"]),
        "aura": boss_record["aura"],
        "image_path": boss_record["image_path"]
    }

    atributos = ["massa", "caos", "carisma", "durabilidade"]
    random.shuffle(atributos)

    # 3. Salva a batalha ativa
    async with db_pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO active_battles (
                user_id, current_level, boss_state, player_deck, round_order
            ) VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (user_id) DO UPDATE SET
                current_level = EXCLUDED.current_level,
                boss_state = EXCLUDED.boss_state,
                player_deck = EXCLUDED.player_deck,
                round_order = EXCLUDED.round_order,
                exhausted_cards = '[]',
                current_round = 0,
                score_player = 0,
                score_boss = 0
        """, user_id, 1, json.dumps(boss_state), json.dumps(selected_serials), json.dumps(atributos))

    del draft_sessions[user_id]

    await callback.message.edit_text("🚨 <b>ALERTA DE ANOMALIA</b> 🚨\n\nChegando na Arena...", parse_mode="HTML")
    await callback.answer()

    # Chama a Arena (que agora só precisa de ler o image_path e enviar a foto)
    await render_and_send_arena(callback.message, user_id, db_pool)


async def render_and_send_arena(message: types.Message, user_id: int, db_pool):
    # 1. Busca os dados da batalha no banco
    async with db_pool.acquire() as conn:
        battle_record = await conn.fetchrow("""
            SELECT boss_state, player_deck, round_order, current_round, current_level
            FROM active_battles
            WHERE user_id = $1
        """, user_id)

    if not battle_record:
        await message.answer("Erro: Nenhuma batalha ativa encontrada.")
        return

    boss_data = json.loads(battle_record['boss_state'])
    round_order = json.loads(battle_record['round_order'])
    current_round = battle_record['current_round']

    # 2. Descobre qual é o status a ser combatido agora
    if current_round < 4:
        active_stat = round_order[current_round]
        boss_target_value = boss_data['stats'][active_stat]
        title = f"⚔️ ROUND {current_round + 1}: {active_stat.upper()} ⚔️"
    else:
        active_stat = "aura"
        boss_target_value = boss_data['aura']
        title = "⚠️ MORTE SÚBITA: AURA ⚠️"

    # 3. Renderiza a Imagem do Boss (256x512)
    # Criamos um sprite vazio genérico para o boss por agora (ou pode usar um fixo se preferir)
    dummy_sprite = Image.new("RGBA", (32, 32), (50, 0, 50, 255))

    boss_image = render_boss_card_image(
        sprite_rect=dummy_sprite,
        tier=boss_data['tier'],
        pattern=boss_data['pattern'],
        anomaly=boss_data['anomaly'],
        seed_value=boss_data['seed'],
        render_style="retro"
    )

    # Converte a imagem Pillow para enviar via Telegram
    img_byte_arr = io.BytesIO()
    boss_image.save(img_byte_arr, format='PNG')
    img_byte_arr.seek(0)
    tg_file = BufferedInputFile(img_byte_arr.getvalue(), filename=f"boss_{boss_data['seed']}.png")

    # 4. Constrói a legenda (Interface Textual)
    level_name = f"NÍVEL {battle_record['current_level']}"

    caption = (
        f"👾 <b>BOSS {level_name}</b> | {boss_data['anomaly']}\n"
        f"<i>Padrão: {boss_data['pattern'].replace('_', ' ').title()}</i>\n\n"
        f"<b>{title}</b>\n"
        f"Alvo: <b>{boss_target_value}</b>\n"
        f"Seu Poder: <b>0</b>\n\n"
        f"<i>Selecione as suas cartas abaixo:</i>"
    )

    # 5. Envia para o chat (O teclado será gerado no passo seguinte)
    await message.answer_photo(
        photo=tg_file,
        caption=caption,
        parse_mode="HTML"
        # reply_markup=get_arena_keyboard(...) <- Adicionaremos isto a seguir!
    )

@dp.message(CommandStart())
async def command_start_handler(message: types.Message, db_pool) -> None:
    telegram_id = message.from_user.id
    username = message.from_user.username

    # Removes previous interface and deletes the /start command sent by the user
    await clear_chat_interface(telegram_id)
    try:
        await message.delete()
    except Exception:
        pass

    query = """
        INSERT INTO users (telegram_id, username)
        VALUES ($1, $2)
        ON CONFLICT (telegram_id) DO NOTHING;
    """
    async with db_pool.acquire() as conn:
        await conn.execute(query, telegram_id, username)

    welcome_text = (
        f"✨ <b>Central do Colecionador</b> ✨\n\n"
        f"Bem-vindo, <b>{message.from_user.full_name}</b>!\n"
        "Use o painel abaixo para abrir novos pacotes ou inspecionar suas cartas."
    )

    sent = await message.answer(
        welcome_text,
        reply_markup=get_main_hub_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[telegram_id] = sent.message_id


# --- Daily Reward ---
@dp.message(F.text == "🎁 Check-in Diário")
@dp.message(Command("daily"))
async def handle_daily(message: types.Message, db_pool) -> None:
    user_id = message.from_user.id

    # 1. Clears previous screen and deletes the user's trigger command
    await clear_chat_interface(user_id)
    try:
        await message.delete()
    except Exception:
        pass

    success, msg, new_bal = await claim_daily_reward(db_pool, user_id, reward=10)

    if success:
        text = (
            f"🎁 <b>Recompensa Diária Coletada!</b>\n\n"
            f"+10 créditos adicionados.\n"
            f"💰 <b>Saldo Atual:</b> {new_bal} créditos."
        )
    else:
        text = f"⏳ <b>Check-in Diário</b>\n\n{msg}"

    sent = await message.answer(
        text,
        reply_markup=get_hub_return_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[user_id] = sent.message_id


# --- Coupons ---
@dp.message(F.text == "🎟️ Inserir Cupom")
@dp.message(Command("coupon"))
async def handle_coupon_prompt(message: types.Message, state: FSMContext) -> None:
    user_id = message.from_user.id

    await clear_chat_interface(user_id)
    try:
        await message.delete()
    except Exception:
        pass

    await state.set_state(CouponStates.waiting_for_code)

    sent = await message.answer(
        "🎟️ <b>Resgatar Cupom de Créditos</b>\n\n"
        "Envie o código do seu cupom abaixo:",
        reply_markup=get_hub_return_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_PROMPT_MSG[user_id] = sent.message_id
    ACTIVE_MENU_MSG[user_id] = sent.message_id

@dp.message(CouponStates.waiting_for_code)
async def process_coupon_input(message: types.Message, state: FSMContext, db_pool) -> None:
    user_id = message.from_user.id
    code = message.text.strip()
    await state.clear()

    # 1. Deletes the message typed by the user with the code
    try:
        await message.delete()
    except Exception:
        pass

    # 2. Deletes the previous bot message ("Send the code...")
    prompt_id = ACTIVE_PROMPT_MSG.pop(user_id, None)
    if prompt_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=prompt_id)
        except Exception:
            pass

    success, feedback, new_bal = await redeem_coupon(db_pool, user_id, code)

    if success:
        text = (
            f"✅ <b>Cupom Resgatado!</b>\n\n"
            f"{feedback}\n"
            f"💰 <b>Saldo Atual:</b> {new_bal} créditos."
        )
    else:
        text = f"❌ <b>Falha ao resgatar:</b>\n{feedback}"

    sent = await message.answer(
        text,
        reply_markup=get_hub_return_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[user_id] = sent.message_id

@dp.message(F.text == "👤 Meu Perfil")
@dp.message(Command("profile"))
async def handle_user_profile(message: types.Message, db_pool) -> None:
    user_id = message.from_user.id

    # Clean up hanging inspection card & previous menu
    await clear_user_inspection(user_id)
    await clear_user_menu(user_id)
    try:
        await message.delete()
    except Exception:
        pass

    profile = await get_user_profile(db_pool, user_id)
    if not profile:
        await message.answer("⚠️ Perfil não encontrado. Envie /start para inicializar sua conta.")
        return

    joined_date = profile["created_at"].strftime("%d/%m/%Y") if profile["created_at"] else "N/A"
    username_display = f"@{profile['username']}" if profile['username'] else message.from_user.first_name

    profile_text = (
        f"👤 <b>PERFIL DO COLECIONADOR</b>\n"
        f"<code>────────────────────────</code>\n"
        f"• <b>{username_display}</b>\n"
        f"• <b>ID:</b> <code>{user_id}</code>\n"
        f"• <b>Membro desde:</b> {joined_date}\n\n"
        f"💰 <b>Saldo Atual:</b> {profile['currency']} créditos\n\n"
        f"📊 <b>ESTATÍSTICAS</b>\n"
        f"<code>────────────────────────</code>\n"
        f"🎴 <b>Total de Cartas:</b> {profile['total_cards']}\n"
        f"✨ <b>Holográficas / Especiais:</b> {profile['special_foils']}\n"
        f"⚡ <b>Aura Média:</b> {profile['avg_aura']}\n"
        f"👑 <b>Maior Aura:</b> {profile['max_aura']}\n"
        f"<code>────────────────────────</code>"
    )

    sent = await message.answer(
        profile_text,
        reply_markup=get_hub_return_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[user_id] = sent.message_id


# --- Booster Opening Flow ---
@dp.message(F.text == "📦 Abrir Booster")
@dp.message(Command("open_booster"))
@dp.callback_query(F.data == "open_booster_menu")
async def show_editions_menu(event: types.Message | CallbackQuery, db_pool) -> None:
    user_id = event.from_user.id

    # 1. Clears previous screen and deletes the fixed button message
    if isinstance(event, types.Message):
        await clear_chat_interface(user_id)
        try:
            await event.delete()
        except Exception:
            pass

    editions = await get_active_editions(db_pool)
    if not editions:
        text = "⚠️ Nenhuma edição disponível para compra no momento."
        if isinstance(event, CallbackQuery):
            await event.message.edit_text(text, reply_markup=get_hub_return_keyboard())
            await event.answer()
        else:
            sent = await event.answer(text, reply_markup=get_hub_return_keyboard())
            ACTIVE_MENU_MSG[user_id] = sent.message_id
        return

    text = "📦 <b>Loja de Boosters</b>\n\nSelecione a edição desejada:"
    kb = get_editions_keyboard(editions)

    if isinstance(event, CallbackQuery):
        await event.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await event.answer()
    else:
        sent = await event.answer(text, reply_markup=kb, parse_mode="HTML")
        ACTIVE_MENU_MSG[user_id] = sent.message_id

@dp.callback_query(F.data.startswith("buy_ed:"))
async def choose_booster_type(callback: CallbackQuery, db_pool) -> None: # <-- Adicione o db_pool aqui
    edition_code = callback.data.split(":")[1]
    text = (
        f"🎴 <b>Edição: {edition_code}</b>\n\n"
        "Escolha a categoria do pacote:"
    )

    # Gere o teclado com await
    kb = await get_booster_tier_keyboard(edition_code, db_pool)

    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data.startswith("ed_page:"))
async def paginate_editions_menu(callback: CallbackQuery, db_pool) -> None:
    page = int(callback.data.split(":")[1])

    # Busca as edições novamente
    editions = await get_active_editions(db_pool)

    text = "📦 <b>Loja de Boosters</b>\n\nSelecione a edição desejada:"
    kb = get_editions_keyboard(editions, page=page)

    # Edita apenas o teclado e o texto da mensagem existente
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data.startswith("buy_pack:"))
async def execute_booster_purchase(callback: CallbackQuery, db_pool) -> None:
    _, ed_code, pack_key = callback.data.split(":")
    user_id = callback.from_user.id

    await clear_chat_interface(user_id)

    status, balance, drawn_cards, refunds = await buy_and_open_booster(db_pool, user_id, ed_code, pack_key)

    if status == "INSUFFICIENT_FUNDS":
        await callback.answer("Saldo insuficiente para este pacote.", show_alert=True)
        return

    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()

    ACTIVE_BOOSTER_MSGS[user_id] = []

    # Send the cards that were successfully pulled
    for card in drawn_cards:
        caption = format_card_caption(card)
        media_source, is_local = resolve_card_media(card)

        sent_msg = await bot.send_document(
            chat_id=user_id, document=media_source, caption=caption, parse_mode="HTML"
        )
        ACTIVE_BOOSTER_MSGS[user_id].append(sent_msg.message_id)

    # Build the final summary text
    summary_text = (
        f"🎉 <b>Compra confirmada!</b>\n\n"
        f"🎴 Cartas obtidas: <b>{len(drawn_cards)}</b>"
    )

    # If any slots were out of stock, add the Dusting/Refund log
    if refunds:
        summary_text += "\n\n💸 <b>Estoque Esgotado (Compensação):</b>\n"
        total_dust = 0
        for r in refunds:
            summary_text += f"• 1x {r['tier']} ({r['finish']}) <i>(+{r['value']} C$)</i>\n"
            total_dust += r['value']
        summary_text += f"<b>Total Reembolsado:</b> +{total_dust} Créditos"

    summary_text += f"\n\n💰 <b>Saldo Atual:</b> {balance} créditos."

    summary_msg = await callback.message.answer(
        summary_text,
        reply_markup=get_booster_summary_keyboard(ed_code, pack_key),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[user_id] = summary_msg.message_id


@dp.callback_query(F.data == "hub_home")
async def hub_home_callback(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = callback.from_user.id

    await state.clear()

    # Deletes previous menu, open inspection, and all booster cards
    await clear_chat_interface(user_id)
    try:
        await callback.message.delete()
    except Exception:
        pass

    welcome_text = (
        "✨ <b>Central do Colecionador</b> ✨\n\n"
        "O que deseja fazer agora?"
    )
    sent = await callback.message.answer(
        welcome_text,
        reply_markup=get_main_hub_keyboard(),
        parse_mode="HTML"
    )
    ACTIVE_MENU_MSG[user_id] = sent.message_id
    await callback.answer()

@dp.callback_query(F.data.startswith("bpack:"))
async def navigate_booster_pack(callback: CallbackQuery, db_pool) -> None:
    _, pack_id, idx_str = callback.data.split(":")
    idx = int(idx_str)

    pack = ACTIVE_PACKS.get(pack_id)
    if not pack:
        await callback.answer("Este pacote já foi concluído.", show_alert=True)
        return

    card = pack[idx]
    caption = format_card_caption(card)
    keyboard = get_booster_nav_keyboard(pack_id, idx, len(pack))
    media_source, is_local = resolve_card_media(card)

    media = InputMediaDocument(media=media_source, caption=caption, parse_mode="HTML")
    await callback.message.edit_media(media=media, reply_markup=keyboard)

    # Note: Telegram changes the document file_id when sent via edit_media with FSInputFile
    if is_local and callback.message.document:
        new_file_id = callback.message.document.file_id
        card["telegram_file_id"] = new_file_id
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE cards SET telegram_file_id = $1 WHERE serial_code = $2",
                new_file_id, card["serial_code"]
            )
        if DUMP_CHAT_ID:
            await bot.forward_message(
                chat_id=DUMP_CHAT_ID,
                from_chat_id=callback.message.chat.id,
                message_id=callback.message.message_id
            )

    await callback.answer()


@dp.callback_query(F.data.startswith("bpack_finish:"))
async def finish_booster_pack(callback: CallbackQuery) -> None:
    _, pack_id = callback.data.split(":")
    ACTIVE_PACKS.pop(pack_id, None)

    await callback.message.delete()
    await callback.message.answer(
        "🎉 <b>Booster aberto com sucesso!</b> Suas cartas foram guardadas no seu inventário.",
        parse_mode="HTML"
    )
    await callback.answer()

# Step 1: Inventory Landing
@dp.message(F.text == "🎒 Meu Inventário")
@dp.message(Command("inventory"))
@dp.callback_query(F.data == "inv_start")
@dp.callback_query(F.data == "open_inventory")
async def inventory_landing(event: types.Message | CallbackQuery, db_pool) -> None:
    user_id = event.from_user.id

    # 1. FETCH DATA FIRST (Do not delete anything yet)
    collections = await get_user_collections(db_pool, user_id)

    # Handle empty inventory case
    if not collections:
        msg = (
            "🎒 <b>Seu Inventário está vazio.</b>\n"
            "Abra alguns boosters para registrar suas primeiras coleções!"
        )
        if isinstance(event, CallbackQuery):
            await event.message.edit_text(msg, reply_markup=get_hub_return_keyboard(), parse_mode="HTML")
            await event.answer()
        else:
            # Send new message FIRST
            sent = await event.answer(msg, reply_markup=get_hub_return_keyboard(), parse_mode="HTML")
            # THEN clean old messages
            await clear_chat_interface(user_id)
            try:
                await event.delete()
            except Exception:
                pass
            ACTIVE_MENU_MSG[user_id] = sent.message_id
        return

    # 2. BUILD THE MENU TEXT
    total_cards = sum(col["card_count"] for col in collections)
    text = (
        f"🎒 <b>INVENTÁRIO DO COLECIONADOR</b>\n"
        f"<code>────────────────────────</code>\n"
        f"🎴 <b>Total de Cartas:</b> {total_cards}\n"
        f"📁 <b>Coleções:</b> {len(collections)}\n"
        f"<code>────────────────────────</code>\n"
        f"Selecione uma coleção abaixo para explorar:"
    )

    kb = get_collections_keyboard(collections)

    # 3. SEND/EDIT FIRST, THEN CLEAN UP
    if isinstance(event, CallbackQuery):
        # Editing text is safe, it doesn't leave the chat empty
        await event.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

        # If it came from an inline button ("Back"), clear the card preview if any
        insp_id = ACTIVE_INSPECTION_MSG.pop(user_id, None)
        if insp_id:
            try:
                await bot.delete_message(chat_id=user_id, message_id=insp_id)
            except Exception:
                pass

        await event.answer()
    else:
        # If the action came from a reply keyboard tap (Message), send the new menu FIRST
        sent = await event.answer(text, reply_markup=kb, parse_mode="HTML")

        # NOW that the new menu is safely on screen, clear the old logs and user command
        await clear_chat_interface(user_id)
        try:
            await event.delete()
        except Exception:
            pass

        ACTIVE_MENU_MSG[user_id] = sent.message_id


# Step 2.5: Sub-filters (Categories or Aura buckets)
@dp.callback_query(F.data.startswith("inv_mode:"))
async def inventory_subfilters(callback: CallbackQuery, db_pool) -> None:
    _, edition_code, mode = callback.data.split(":")
    counts = await get_collection_filter_counts(db_pool, callback.from_user.id, edition_code)

    title = "🏷️ <b>Filtrar por Categoria</b>" if mode == "cat" else "⚡ <b>Filtrar por Faixa de Aura</b>"
    text = f"🎴 <b>{edition_code}</b> • {title}\n\nEscolha o grupo:"

    await callback.message.edit_text(
        text,
        reply_markup=get_subfilter_keyboard(edition_code, mode, counts),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(F.text == "⚔️ Montar Deck")
@dp.message(Command("build_deck"))
async def start_deck_builder(message: types.Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    await clear_chat_interface(user_id)
    try:
        await message.delete()
    except Exception:
        pass

    text = (
        "⚔️ <b>CONSTRUTOR DE DECKS</b>\n\n"
        "Selecione o formato do deck que deseja montar.\n"
        "<i>Lembre-se: Você só pode ter um deck ativo por formato.</i>"
    )
    sent = await message.answer(text, reply_markup=get_deck_format_keyboard(), parse_mode="HTML")
    ACTIVE_MENU_MSG[user_id] = sent.message_id

@dp.callback_query(DeckBuilderStates.selecting_cards, F.data.startswith("inv_inspect:"))
async def toggle_card_in_deck(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
    serial_code = callback.data.split(":")[1]
    data = await state.get_data()
    selected_cards = data.get("selected_cards", [])

    card = await get_card_for_inspection(db_pool, callback.from_user.id, serial_code)
    if not card:
        await callback.answer("Carta não encontrada.", show_alert=True)
        return

    if serial_code in selected_cards:
        selected_cards.remove(serial_code)
        action_msg = "❌ Removida do deck"
    else:
        if len(selected_cards) >= 5:
            await callback.answer("O deck já tem 5 cartas! Remova uma primeiro.", show_alert=True)
            return
        selected_cards.append(serial_code)
        action_msg = "✅ Adicionada ao deck"

    # Recalcular Aura com as cartas atualmente selecionadas
    total_aura = 0
    if selected_cards:
        query = """
            SELECT SUM(c.aura) as total_aura
            FROM cards c
            JOIN print_runs pr ON c.print_run_id = pr.id
            WHERE c.serial_code = ANY($1)
        """
        async with db_pool.acquire() as conn:
            result = await conn.fetchrow(query, selected_cards)
            total_aura = result["total_aura"] if result and result["total_aura"] else 0

    await state.update_data(selected_cards=selected_cards, current_aura=total_aura)
    await callback.answer(action_msg)

# Roteador dinâmico seguro: Copia o evento e injeta os novos dados
    last_show = data.get("last_inv_show")
    if last_show:
        try:
            # Tenta usar a versão Pydantic v2
            cb_copy = callback.model_copy(update={"data": last_show})
        except AttributeError:
            # Alternativa se estiver a rodar o Pydantic v1
            cb_copy = callback.copy(update={"data": last_show})

        if last_show.startswith("inv_show:"):
            await inventory_show_cards(cb_copy, state, db_pool)
        elif last_show.startswith("inv_filter:"):
            await inventory_apply_filter(cb_copy, state, db_pool)



def get_draw_another_keyboard() -> InlineKeyboardMarkup:
    """Cria os botões inline para ficar debaixo da carta sorteada."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎲 Sortear Outra", callback_data="draw_another")],
        [InlineKeyboardButton(text="🏠 Fechar Sorteio", callback_data="hub_home")]
    ])

# Este é o gatilho original (pelo teclado do Hub ou comando /sortear)
@dp.message(Command("sortear"))
@dp.message(F.text == "🎲 Sortear Carta")
async def draw_random_owned_card(message: types.Message, db_pool) -> None:
    user_id = message.from_user.id

    card = await get_random_owned_card(db_pool, user_id)
    if not card:
        await message.answer("⚠️ <b>Inventário Vazio!</b>\nAbra alguns boosters primeiro!", parse_mode="HTML")
        return

    media_source, is_local = resolve_card_media(card)
    final_caption = f"🎲 <b>Sorteio da Coleção:</b>\n\n{format_card_caption(card)}"

    # Envia a primeira mensagem com o teclado inline
    await bot.send_document(
        chat_id=user_id,
        document=media_source,
        caption=final_caption,
        parse_mode="HTML",
        reply_markup=get_draw_another_keyboard()
    )

# Este é o novo gatilho (acionado quando clicam no botão "Sortear Outra")
@dp.callback_query(F.data == "draw_another")
async def redraw_random_card(callback: types.CallbackQuery, db_pool) -> None:
    user_id = callback.from_user.id
    card = await get_random_owned_card(db_pool, user_id)

    if not card:
        await callback.answer("Inventário Vazio!", show_alert=True)
        return

    media_source, is_local = resolve_card_media(card)
    final_caption = f"🎲 <b>Sorteio da Coleção:</b>\n\n{format_card_caption(card)}"

    # Empacota a nova imagem e texto no formato exigido para edição
    new_media = InputMediaDocument(media=media_source, caption=final_caption, parse_mode="HTML")

    try:
        # Edita a mensagem atual em vez de enviar uma nova!
        await callback.message.edit_media(media=new_media, reply_markup=get_draw_another_keyboard())
    except TelegramBadRequest:
        # Se por sorteio o banco puxar exatamente a MESMA carta, o Telegram dá erro dizendo que
        # a mensagem não foi modificada. Nós ignoramos o erro silenciosamente.
        pass

    await callback.answer() # Tira o ícone de carregamento do botão




@dp.callback_query(F.data.startswith("deck_fmt:"))
async def choose_deck_format(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
    format_tier = callback.data.split(":")[1]

    await state.set_state(DeckBuilderStates.selecting_cards)
    await state.update_data(
        format_tier=format_tier,
        selected_cards=[],
        current_aura=0
    )

    # Abre o inventário diretamente com o HUD do deck anexado
    collections = await get_user_collections(db_pool, callback.from_user.id)
    if not collections:
        await callback.answer("Você não tem cartas para montar deck.", show_alert=True)
        return

    text = (
        f"🛠️ <b>Montando Deck: {format_tier}</b>\n"
        f"🎴 <b>Cartas:</b> 0/5 | ⚡ <b>Aura:</b> 0\n\n"
        f"🎒 <b>Selecione uma coleção abaixo para buscar suas cartas:</b>"
    )

    kb = get_collections_keyboard(collections)
    nav_buttons = get_deck_builder_nav_keyboard(0).inline_keyboard
    kb.inline_keyboard.extend(nav_buttons)

    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


# Step 3: Card List View (Name + Aura only)
@dp.callback_query(F.data.startswith("inv_show:"))
async def inventory_show_cards(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
    _, edition_code, mode, val, page_str = callback.data.split(":")
    page = int(page_str)
    user_id = callback.from_user.id
    page_size = 8

    await clear_user_inspection(user_id)

    total, cards = await get_collection_cards(
        db_pool, user_id, edition_code, mode, val, page=page, page_size=page_size
    )

    if not cards:
        await callback.answer("Nenhuma carta encontrada nesta faixa.", show_alert=True)
        return

    # Verificar contexto da Máquina de Estados
    current_state = await state.get_state()
    is_building = current_state == DeckBuilderStates.selecting_cards.state
    state_data = await state.get_data() if is_building else {}

    selected_cards = state_data.get("selected_cards", [])
    current_aura = state_data.get("current_aura", 0)
    format_tier = state_data.get("format_tier", "")

    # Guardar a navegação atual para que o toggle_card_in_deck saiba onde voltar
    @dp.callback_query(DeckBuilderStates.selecting_cards, F.data.startswith("inv_inspect:"))
    async def toggle_card_in_deck(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
        serial_code = callback.data.split(":")[1]
        data = await state.get_data()
        selected_cards = data.get("selected_cards", [])

        card = await get_card_for_inspection(db_pool, callback.from_user.id, serial_code)
        if not card:
            await callback.answer("Carta não encontrada.", show_alert=True)
            return

        if serial_code in selected_cards:
            selected_cards.remove(serial_code)
            action_msg = "❌ Removida do deck"
        else:
            if len(selected_cards) >= 5:
                await callback.answer("O deck já tem 5 cartas! Remova uma primeiro.", show_alert=True)
                return
            selected_cards.append(serial_code)
            action_msg = "✅ Adicionada ao deck"

        total_aura = 0
        if selected_cards:
                # CORRECTED: Calculate sum using c.aura directly from the cards table
                query = """
                    SELECT SUM(c.aura) as total_aura
                    FROM cards c
                    WHERE c.serial_code = ANY($1)
                """
                async with db_pool.acquire() as conn:
                    result = await conn.fetchrow(query, selected_cards)
                    total_aura = result["total_aura"] if result and result["total_aura"] else 0

        await state.update_data(selected_cards=selected_cards, current_aura=total_aura)
        await callback.answer(action_msg)

        # Roteador dinâmico: descobre onde você estava e recarrega a interface certa
        last_show = data.get("last_inv_show")
        if last_show:
            callback.data = last_show
            if last_show.startswith("inv_show:"):
                await inventory_show_cards(callback, state, db_pool)
            elif last_show.startswith("inv_filter:"):
                await inventory_apply_filter(callback, state, db_pool)


# Step 4: Card Inspection (Dispatches single document without modifying the menu)
@dp.callback_query(F.data.startswith("inv_inspect:"))
async def inventory_inspect_card(callback: CallbackQuery, db_pool) -> None:
    serial_code = callback.data.split(":")[1]
    user_id = callback.from_user.id

    card = await get_card_for_inspection(db_pool, user_id, serial_code)
    if not card:
        await callback.answer("Carta não encontrada.", show_alert=True)
        return

    # Delete previous card preview before opening the new one
    await clear_user_inspection(user_id)

    caption = format_card_caption(dict(card))
    media_source, is_local = resolve_card_media(dict(card))

    sent = await bot.send_document(
        chat_id=user_id,
        document=media_source,
        caption=caption,
        parse_mode="HTML"
    )

    # Store message ID for cleanup on the next tap or menu change
    ACTIVE_INSPECTION_MSG[user_id] = sent.message_id

    if is_local and sent.document:
        new_file_id = sent.document.file_id
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE cards SET telegram_file_id = $1 WHERE serial_code = $2",
                new_file_id, serial_code
            )

    await callback.answer()


# When the user clicks an Edition in the inventory or navigates Album pages
@dp.callback_query(F.data.startswith("inv_album:") | F.data.startswith("inv_ed:"))
async def show_inventory_album(callback: CallbackQuery, db_pool) -> None:
    user_id = callback.from_user.id
    parts = callback.data.split(":")

    # If from inv_ed:ED_CODE, page is 0. If from inv_album:ED_CODE:PAGE, fetch the page.
    edition_code = parts[1]
    page = int(parts[2]) if len(parts) > 2 else 0

    album_data = await get_user_album_by_edition(db_pool, user_id, edition_code)

    if not album_data:
        await callback.answer("Você ainda não possui cartas desta edição.", show_alert=True)
        return

    text = f"📖 <b>Álbum da Edição</b>\nSelecione um personagem para visualizar suas cópias:"
    keyboard = get_inventory_album_keyboard(album_data, edition_code, page)

    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(DeckBuilderStates.selecting_cards, F.data == "deck_save")
async def save_deck_handler(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
    data = await state.get_data()
    selected_cards = data.get("selected_cards", [])
    format_tier = data.get("format_tier")

    if len(selected_cards) != 5:
        await callback.answer("Precisa de exatamente 5 cartas.", show_alert=True)
        return

    success, message_text = await validate_and_save_deck(db_pool, callback.from_user.id, format_tier, selected_cards)

    if success:
        await state.clear()
        await callback.message.edit_text(f"🎉 <b>Sucesso!</b>\n\n{message_text}", reply_markup=get_hub_return_keyboard(), parse_mode="HTML")
    else:
        # Se falhar (ex: Singleton violado ou limite de aura quebrado), alerta o jogador e mantém no ecrã de seleção
        await callback.answer(message_text, show_alert=True)


# When the user clicks a Character (print_run_id) from the Album
@dp.callback_query(F.data.startswith("inv_pr:"))
async def show_inventory_filters(callback: CallbackQuery) -> None:
    _, print_run_id = callback.data.split(":")

    text = "⚙️ <b>Organizar Cópias</b>\nComo deseja listar as cartas selecionadas?"
    keyboard = get_inventory_filter_keyboard(print_run_id)

    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()

# Quando o usuário escolhe o filtro (Acabamento ou Aura) para um personagem específico
# Quando o usuário escolhe o filtro (Acabamento ou Aura) para um personagem específico
# Quando o usuário escolhe o filtro (Acabamento ou Aura) para um personagem específico
# Quando o usuário escolhe o filtro (Acabamento ou Aura) para um personagem específico
@dp.callback_query(F.data.startswith("inv_filter:"))
async def inventory_apply_filter(callback: CallbackQuery, state: FSMContext, db_pool) -> None:
    try:
        parts = callback.data.split(":")
        filter_type = parts[1]
        print_run_id = parts[2]

        # Lê a página do callback (se não existir, assume página 0)
        page = int(parts[3]) if len(parts) > 3 else 0
        user_id = callback.from_user.id

        # --- INTEGRAÇÃO COM O MODO DE CONSTRUÇÃO ---
        current_state = await state.get_state()
        is_building = current_state == DeckBuilderStates.selecting_cards.state
        state_data = await state.get_data() if is_building else {}

        selected_cards = state_data.get("selected_cards", [])
        current_aura = state_data.get("current_aura", 0)
        format_tier = state_data.get("format_tier", "")

        if is_building:
            await state.update_data(last_inv_show=callback.data)
        # -------------------------------------------

        try:
            pr_id = int(print_run_id)
        except ValueError:
            pr_id = print_run_id

        query = """
            SELECT c.serial_code, c.finish, c.tier, c.aura, c.card_name, pr.base_noun, pr.card_number_str
            FROM cards c
            JOIN print_runs pr ON c.print_run_id = pr.id
            WHERE c.owner_id = $1 AND c.print_run_id = $2
        """
        if filter_type == "aura":
            query += " ORDER BY c.aura DESC, c.serial_code ASC;"
        else:
            query += " ORDER BY c.tier DESC, c.finish DESC, c.serial_code ASC;"

        async with db_pool.acquire() as conn:
            cards = await conn.fetch(query, user_id, pr_id)

        if not cards:
            await callback.answer("Nenhuma carta encontrada.", show_alert=True)
            return

        # ---- PAGINAÇÃO ----
        total = len(cards)
        page_size = 12
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1

        display_cards = cards[page * page_size : (page + 1) * page_size]

        base_noun = display_cards[0]['base_noun']
        card_number = display_cards[0]['card_number_str']
        filter_label = "Faixa de Aura" if filter_type == "aura" else "Acabamento"

        lines = []
        if is_building:
            lines.append(f"🛠️ <b>Montar {format_tier}</b> | 🎴 {len(selected_cards)}/5 | ⚡ Aura: {current_aura}\n")

        lines.append(f"🎴 <b>[{card_number}] {base_noun}</b>")

        if total > 12:
            lines.append(f"<i>Organizado por: {filter_label} ({total} cópias — Pág {page+1}/{total_pages})</i>\n")
        else:
            lines.append(f"<i>Organizado por: {filter_label} ({total} cópias)</i>\n")

        keyboard = []

        for idx, card in enumerate(display_cards, start=(page * page_size) + 1):
            finish_str = str(card.get('finish', 'REGULAR'))
            finish_friendly = finish_str.replace("_", " ").title()

            mark = "✅ " if card['serial_code'] in selected_cards else ""
            lines.append(f"<b>[{idx}]</b> {mark}⚡ {card['aura']} | {card['card_name']} ({finish_friendly})")

            if is_building:
                btn_text = f"Remover [{idx}]" if card['serial_code'] in selected_cards else f"Add [{idx}]"
            else:
                btn_text = f"Insp [{idx}]"

            cb_data = f"inv_inspect:{card['serial_code']}"

            if len(keyboard) > 0 and len(keyboard[-1]) < 3:
                keyboard[-1].append(InlineKeyboardButton(text=btn_text, callback_data=cb_data))
            else:
                keyboard.append([InlineKeyboardButton(text=btn_text, callback_data=cb_data)])

        lines.append("\n<i>Toque nos botões abaixo para interagir:</i>")

        # ---- INJETAR BOTÕES DE PAGINAÇÃO ----
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="⬅️ Anterior", callback_data=f"inv_filter:{filter_type}:{print_run_id}:{page-1}"))
        if page < total_pages - 1:
            nav_row.append(InlineKeyboardButton(text="Próxima ➡️", callback_data=f"inv_filter:{filter_type}:{print_run_id}:{page+1}"))

        if nav_row:
            keyboard.append(nav_row)

        # ---- INJETAR BOTÕES DE CONSTRUÇÃO DE DECK ----
        if is_building:
            deck_nav_buttons = get_deck_builder_nav_keyboard(len(selected_cards)).inline_keyboard
            keyboard.extend(deck_nav_buttons)
        else:
            keyboard.append([InlineKeyboardButton(text="◀️ Voltar", callback_data=f"inv_pr:{print_run_id}")])

        reply_markup = InlineKeyboardMarkup(inline_keyboard=keyboard)
        await callback.message.edit_text("\n".join(lines), reply_markup=reply_markup, parse_mode="HTML")
        await callback.answer()

    except Exception as e:
        logging.error(f"Erro no inventory_apply_filter: {e}")
        await callback.answer("Erro ao carregar os dados. Verifique os logs.", show_alert=True)


@dp.callback_query(F.data == "deck_ignore")
async def ignore_deck_nav(callback: CallbackQuery) -> None:
    """Catches the placeholder button clicks so aiogram doesn't throw unhandled errors."""
    await callback.answer("Select more cards to complete the deck.", show_alert=False)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.info("Initializing database pool...")

    db_pool = await create_pool()

    try:
        logging.info("Starting bot polling...")
        await dp.start_polling(bot, db_pool=db_pool)
    finally:
        logging.info("Closing database pool...")
        await db_pool.close()






if __name__ == "__main__":
    asyncio.run(main())
