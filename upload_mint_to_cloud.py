# upload_mint_to_cloud.py
import sqlite3
import asyncio
import os
import logging
from aiogram import Bot
from aiogram.types import FSInputFile
from dotenv import load_dotenv
from db import create_pool

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
DUMP_CHAT_ID = os.getenv("DUMP_CHAT_ID")
LOCAL_DB_FILE = r"/home/mirtes/trunfinho_local/db/trunfinho.db"

# Adjust this path to match the output_dir used in forge_engine.py
LOCAL_CARDS_DIR = r"/home/mirtes/trunfinho_local/images"

async def sync_tables(sqlite_cursor, pg_conn):
    """Syncs the editions and print_runs tables from SQLite to PostgreSQL."""
    sqlite_cursor.execute("SELECT edition_code, name, is_active FROM editions")
    for ed in sqlite_cursor.fetchall():
        await pg_conn.execute("""
            INSERT INTO editions (edition_code, name, is_active)
            VALUES ($1, $2, $3)
            ON CONFLICT (edition_code) DO NOTHING;
        """, ed[0], ed[1], ed[2])

    sqlite_cursor.execute("""
        SELECT id, edition_code, base_noun, sprite_path, card_number_str,
               stat_ranges_json, max_combinations, mint_cap, total_minted
        FROM print_runs
    """)
    for run in sqlite_cursor.fetchall():
        await pg_conn.execute("""
            INSERT INTO print_runs (
                id, edition_code, base_noun, sprite_path, card_number_str,
                stat_ranges_json, max_combinations, mint_cap, total_minted
            ) VALUES ($1, $2, $3, $4, $5, CAST($6 AS JSONB), $7, $8, $9)
            ON CONFLICT (id) DO UPDATE SET total_minted = EXCLUDED.total_minted;
        """, run[0], run[1], run[2], run[3], run[4], run[5], run[6], run[7], run[8])

async def main():
    """Main execution flow for cloud synchronization."""
    logging.basicConfig(level=logging.INFO)

    if not BOT_TOKEN or not DUMP_CHAT_ID:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN or DUMP_CHAT_ID in .env file.")

    bot = Bot(token=BOT_TOKEN)
    pg_pool = await create_pool()

    sqlite_conn = sqlite3.connect(LOCAL_DB_FILE)
    cursor = sqlite_conn.cursor()

    async with pg_pool.acquire() as pg_conn:
        logging.info("Syncing base tables (Editions & Print Runs)...")
        await sync_tables(cursor, pg_conn)

        # Fetch local cards lacking a Telegram file_id
        cursor.execute("""
            SELECT serial_code, print_run_id, seed_signature, stats_json,
                   tier, anomaly, finish, holo_style, mint_batch, image_path
            FROM cards
            WHERE telegram_file_id IS NULL
        """)
        unuploaded_cards = cursor.fetchall()

        logging.info(f"Found {len(unuploaded_cards)} local cards pending cloud upload.")

        for card in unuploaded_cards:
            (serial_code, print_run_id, seed_signature, stats_json,
             tier, anomaly, finish, holo_style, mint_batch, image_path) = card

            full_image_path = os.path.join(LOCAL_CARDS_DIR, image_path)
            if not os.path.exists(full_image_path):
                logging.error(f"Missing local file: {full_image_path}")
                continue

            logging.info(f"Uploading {serial_code} to Telegram servers...")

            # 1. Upload to Telegram to generate file_id
            photo = FSInputFile(full_image_path)
            msg = await bot.send_photo(chat_id=DUMP_CHAT_ID, photo=photo)
            await asyncio.sleep(1.5)
            telegram_file_id = msg.photo[-1].file_id

            # 2. Update local SQLite constraint
            cursor.execute("""
                UPDATE cards SET telegram_file_id = ? WHERE serial_code = ?
            """, (telegram_file_id, serial_code))
            sqlite_conn.commit()

            # 3. Push complete record to Vercel Postgres
            await pg_conn.execute("""
                INSERT INTO cards (
                    serial_code, print_run_id, seed_signature, stats_json,
                    tier, anomaly, finish, holo_style, mint_batch, image_path, telegram_file_id
                ) VALUES ($1, $2, $3, CAST($4 AS JSONB), $5, $6, $7, $8, $9, $10, $11)
                ON CONFLICT DO NOTHING;
            """, serial_code, print_run_id, seed_signature, stats_json,
                 tier, anomaly, finish, holo_style, mint_batch, image_path, telegram_file_id)

    await pg_pool.close()
    sqlite_conn.close()
    await bot.session.close()
    logging.info("Synchronization complete.")

if __name__ == "__main__":
    asyncio.run(main())
