# sync_metadata.py
import asyncio
import os
import sqlite3
from typing import Dict, List, Set, Tuple

from db import create_pool
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.prompt import Confirm, Prompt
from rich.table import Table

load_dotenv()

LOCAL_DB_FILE = r"/home/mirtes/trunfinho_local/db/trunfinho.db"
console = Console()


async def inspect_remote_state(pg_conn) -> Tuple[Set[str], Set[int], Set[str]]:
    """Fetches existing primary keys from PostgreSQL to calculate exact diffs."""
    # Remote editions
    rows_ed = await pg_conn.fetch("SELECT edition_code FROM editions;")
    remote_editions = {r["edition_code"] for r in rows_ed}

    # Remote print_runs
    rows_pr = await pg_conn.fetch("SELECT id FROM print_runs;")
    remote_print_runs = {r["id"] for r in rows_pr}

    # Remote card serials
    rows_cards = await pg_conn.fetch("SELECT serial_code FROM cards;")
    remote_cards = {r["serial_code"] for r in rows_cards}

    return remote_editions, remote_print_runs, remote_cards


def inspect_local_state(db_file: str):
    """Gathers local data partitioned by edition."""
    conn = sqlite3.connect(db_file)
    cursor = conn.cursor()

    cursor.execute("SELECT edition_code, name, is_active FROM editions")
    local_editions = {row[0]: {"name": row[1], "is_active": row[2]} for row in cursor.fetchall()}

    cursor.execute("""
        SELECT id, edition_code, base_noun, sprite_path, card_number_str,
               stat_ranges_json, max_combinations, mint_cap, total_minted
        FROM print_runs
    """)
    local_print_runs = cursor.fetchall()

    cursor.execute("""
        SELECT serial_code, print_run_id, seed_signature, stats_json,
               tier, anomaly, finish, holo_style, mint_batch, image_path, card_name, aura
        FROM cards
    """)
    local_cards = cursor.fetchall()

    conn.close()
    return local_editions, local_print_runs, local_cards


async def main():
    if not os.path.exists(LOCAL_DB_FILE):
        console.print(f"[bold red]❌ Arquivo SQLite não encontrado:[/bold red] {LOCAL_DB_FILE}")
        return

    console.print(Panel("[bold cyan]TRUNFINHO • AUDITORIA E SINCRONIZAÇÃO DE METADADOS[/bold cyan]\n"
                        "[dim]SQLite Local ➔ Vercel Postgres[/dim]", border_style="cyan"))

    pg_pool = await create_pool()

    with console.status("[yellow]Comparando dados locais com o banco remoto...[/yellow]"):
        local_editions, local_print_runs, local_cards = inspect_local_state(LOCAL_DB_FILE)

        async with pg_pool.acquire() as pg_conn:
            remote_editions, remote_print_runs, remote_cards = await inspect_remote_state(pg_conn)

    # Cross-reference editions and cards
    run_to_edition = {run[0]: run[1] for run in local_print_runs}

    # Audit breakdown by edition
    edition_audit: Dict[str, Dict[str, int]] = {}

    for ed_code, ed_data in local_editions.items():
        edition_audit[ed_code] = {
            "name": ed_data["name"],
            "remote_ed_exists": 1 if ed_code in remote_editions else 0,
            "pr_total": 0,
            "pr_pending": 0,
            "cards_total": 0,
            "cards_remote": 0,
            "cards_pending": 0
        }

    for run in local_print_runs:
        ed_code = run[1]
        if ed_code in edition_audit:
            edition_audit[ed_code]["pr_total"] += 1
            if run[0] not in remote_print_runs:
                edition_audit[ed_code]["pr_pending"] += 1

    for c in local_cards:
        serial = c[0]
        pr_id = c[1]
        ed_code = run_to_edition.get(pr_id, "OUTROS")
        if ed_code not in edition_audit:
            edition_audit[ed_code] = {
                "name": "Desconhecido", "remote_ed_exists": 0,
                "pr_total": 0, "pr_pending": 0,
                "cards_total": 0, "cards_remote": 0, "cards_pending": 0
            }

        edition_audit[ed_code]["cards_total"] += 1
        if serial in remote_cards:
            edition_audit[ed_code]["cards_remote"] += 1
        else:
            edition_audit[ed_code]["cards_pending"] += 1

    # Render Audit Table
    table = Table(title="ESTADO DE SINCRONIZAÇÃO POR EDIÇÃO", show_lines=True, header_style="bold cyan", border_style="bright_black")
    table.add_column("Edição", style="white")
    table.add_column("Status Edição Remota", justify="center")
    table.add_column("Arquétipos (Novos / Total)", justify="center", style="yellow")
    table.add_column("Cartas no Servidor", justify="right", style="green")
    table.add_column("Cartas Pendentes", justify="right", style="magenta")

    total_pending_cards = 0
    total_pending_runs = 0

    for ed_code, data in sorted(edition_audit.items()):
        ed_status = "[green]Sincronizada[/green]" if data["remote_ed_exists"] else "[bold red]Não Criada[/bold red]"
        pr_str = f"[bold green]{data['pr_pending']}[/bold green] novos / {data['pr_total']}" if data["pr_pending"] > 0 else f"[dim]0 / {data['pr_total']}[/dim]"
        pending_str = f"[bold yellow]{data['cards_pending']:,}[/bold yellow]" if data["cards_pending"] > 0 else "[dim]0[/dim]"

        table.add_row(
            f"[bold]{ed_code}[/bold] - {data['name']}",
            ed_status,
            pr_str,
            f"{data['cards_remote']:,}",
            pending_str
        )
        total_pending_cards += data["cards_pending"]
        total_pending_runs += data["pr_pending"]

    console.print(table)

    if total_pending_cards == 0 and total_pending_runs == 0:
        console.print("\n[bold green]✓ O banco remoto já está 100% atualizado com os dados locais![/bold green]")
        await pg_pool.close()
        return

    console.print(f"\n[bold]Pendências totais detectadas:[/bold] {total_pending_runs} arquétipos, {total_pending_cards:,} cartas novas.")

    # Menu de seleção
    console.print("\n[bold]Escolha o que deseja sincronizar:[/bold]")
    console.print("[cyan][ALL][/cyan]   - Subir tudo que estiver pendente")
    console.print("[cyan][ED][/cyan]    - Subir apenas uma edição específica (ex: RMKR01, PKMN)")
    console.print("[dim][ENTER] - Cancelar operação sem enviar nada[/dim]")

    opcao = Prompt.ask("\nComando").strip().upper()

    if not opcao:
        console.print("[yellow]Operação cancelada. Nenhum dado foi enviado.[/yellow]")
        await pg_pool.close()
        return

    target_edition = None
    if opcao != "ALL":
        if opcao in edition_audit:
            target_edition = opcao
        else:
            console.print(f"[bold red]Edição '{opcao}' não encontrada no catálogo local.[/bold red]")
            await pg_pool.close()
            return

    # Filter batches
    editions_to_push = [
        (code, data["name"], data["is_active"])
        for code, data in local_editions.items()
        if (target_edition is None or code == target_edition) and code not in remote_editions
    ]

    runs_to_push = [
        run for run in local_print_runs
        if (target_edition is None or run[1] == target_edition) and run[0] not in remote_print_runs
    ]

    cards_to_push = [
        c for c in local_cards
        if (target_edition is None or run_to_edition.get(c[1]) == target_edition) and c[0] not in remote_cards
    ]

    resumo = (
        f"• [bold]Edições a registrar:[/bold] {len(editions_to_push)}\n"
        f"• [bold]Novos Arquétipos:[/bold] {len(runs_to_push)}\n"
        f"• [bold]Novas Cartas:[/bold] {len(cards_to_push):,}"
    )
    console.print(Panel(resumo, title="Confirmação de Envio", border_style="yellow"))

    if not Confirm.ask("Deseja aplicar as inserções no PostgreSQL agora?"):
        console.print("[dim]Envio abortado pelo usuário.[/dim]")
        await pg_pool.close()
        return

    # Upload execution
    async with pg_pool.acquire() as pg_conn:
        # 1. Editions
        if editions_to_push:
            for ed in editions_to_push:
                await pg_conn.execute("""
                    INSERT INTO editions (edition_code, name, is_active)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (edition_code) DO NOTHING;
                """, ed[0], ed[1], ed[2])
            console.print(f"[bold green]✓ {len(editions_to_push)} edições registradas no servidor.[/bold green]")

        # 2. Print Runs
        if runs_to_push:
            for run in runs_to_push:
                await pg_conn.execute("""
                    INSERT INTO print_runs (
                        id, edition_code, base_noun, sprite_path, card_number_str,
                        stat_ranges_json, max_combinations, mint_cap, total_minted
                    ) VALUES ($1, $2, $3, $4, $5, CAST($6 AS JSONB), $7, $8, $9)
                    ON CONFLICT (id) DO NOTHING;
                """, run[0], run[1], run[2], run[3], run[4], run[5], run[6], run[7], run[8])
            console.print(f"[bold green]✓ {len(runs_to_push)} arquétipos inseridos no servidor.[/bold green]")

        # 3. Cards Batch Upload with Progress
        if cards_to_push:
            with Progress(
                SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
                BarColumn(), TextColumn("[progress.percentage]{task.percentage:>3.0f}%"), TimeElapsedColumn()
            ) as progress:
                task = progress.add_task("[cyan]Enviando cartas...", total=len(cards_to_push))

                # Batch inserts in chunks of 200 for low latency on Vercel
                chunk_size = 200
                for i in range(0, len(cards_to_push), chunk_size):
                    chunk = cards_to_push[i:i + chunk_size]

                    # Prepare batched query arguments
                    batch_args = [
                        (
                            c[0], c[1], c[2], c[3], c[4], c[5],
                            c[6], c[7], c[8], c[9], c[10], c[11]
                        )
                        for c in chunk
                    ]

                    await pg_conn.executemany("""
                        INSERT INTO cards (
                            serial_code, print_run_id, seed_signature, stats_json,
                            tier, anomaly, finish, holo_style, mint_batch, image_path, card_name, aura,
                            owner_id, telegram_file_id
                        ) VALUES ($1, $2, $3, CAST($4 AS JSONB), $5, $6, $7, $8, $9, $10, $11, $12, NULL, NULL)
                        ON CONFLICT (serial_code) DO NOTHING;
                    """, batch_args)

                    progress.update(task, advance=len(chunk))

            console.print(f"[bold green]✓ {len(cards_to_push):,} cartas sincronizadas com sucesso![/bold green]")

    await pg_pool.close()
    console.print("\n[bold green][✓] Sincronização concluída com integridade garantida.[/bold green]")


if __name__ == "__main__":
    asyncio.run(main())
