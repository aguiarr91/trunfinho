# init_db.py
import asyncio
import os
from dotenv import load_dotenv
from db import create_pool

load_dotenv()

async def initialize_database():
    """Drops and recreates the PostgreSQL database schema from scratch."""

    pool = await create_pool()

    schema = """
    -- Drop existing tables to completely reset the schema during testing
    DROP TABLE IF EXISTS cards CASCADE;
    DROP TABLE IF EXISTS print_runs CASCADE;
    DROP TABLE IF EXISTS editions CASCADE;
    -- DROP TABLE IF EXISTS users CASCADE;

    -- Users Table (Required for Telegram bot integration)
    CREATE TABLE IF NOT EXISTS users (
        telegram_id BIGINT PRIMARY KEY,
        username VARCHAR(255),
        currency INT DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    -- 1. Editions Table
    CREATE TABLE editions (
        edition_code VARCHAR PRIMARY KEY,
        name VARCHAR NOT NULL,
        is_active INT DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    -- 2. Print Runs Table (Controls the mint capacity per character/archetype)
    CREATE TABLE print_runs (
        id SERIAL PRIMARY KEY,
        edition_code VARCHAR NOT NULL REFERENCES editions(edition_code),
        base_noun VARCHAR NOT NULL,
        sprite_path TEXT NOT NULL,
        card_number_str VARCHAR NOT NULL,
        stat_ranges_json JSONB NOT NULL,
        max_combinations INT NOT NULL,
        mint_cap INT NOT NULL,
        total_minted INT DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (edition_code, base_noun)
    );

    -- 3. Cards Table (Instances of minted cards with anti-clone DNA constraint)
    CREATE TABLE cards (
        serial_code VARCHAR PRIMARY KEY,
        print_run_id INT NOT NULL REFERENCES print_runs(id),
        seed_signature VARCHAR NOT NULL,
        stats_json JSONB NOT NULL,
        tier VARCHAR NOT NULL,
        anomaly VARCHAR NOT NULL,
        finish VARCHAR NOT NULL,
        holo_style VARCHAR,
        mint_batch INT NOT NULL DEFAULT 1,
        image_path TEXT NOT NULL,
        telegram_file_id VARCHAR,
        owner_id BIGINT REFERENCES users(telegram_id) ON DELETE SET NULL,
        minted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        card_name VARCHAR NOT NULL,
        aura INT,
        UNIQUE (print_run_id, seed_signature)
    );

    -- Create indexes for faster queries in Telegram Bot operations
    CREATE INDEX idx_cards_owner ON cards(owner_id);
    CREATE INDEX idx_cards_tier ON cards(tier);
    CREATE INDEX idx_cards_finish ON cards(finish);
    """

    async with pool.acquire() as conn:
        await conn.execute(schema)

        # Insert the initial Base Edition
        await conn.execute("""
            INSERT INTO editions (edition_code, name, is_active)
            VALUES ('1ED', 'Primeira Edição', 1)
            ON CONFLICT (edition_code) DO NOTHING;
        """)

    await pool.close()
    print("[SUCCESS] Vercel PostgreSQL Database wiped and re-initialized successfully.")

if __name__ == "__main__":
    asyncio.run(initialize_database())
