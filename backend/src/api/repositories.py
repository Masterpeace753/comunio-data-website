from __future__ import annotations

from datetime import date
from typing import Literal

import psycopg2
from psycopg2.extensions import connection as PgConnection

from .errors import RepositoryUnavailableError, ResourceNotFoundError


def _execute(connection: PgConnection, query: str, parameters: tuple = ()) -> list[tuple]:
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, parameters)
            return cursor.fetchall()
    except psycopg2.Error as exc:
        raise RepositoryUnavailableError("database_query_failed") from exc


def _execute_one(connection: PgConnection, query: str, parameters: tuple = ()) -> tuple | None:
    try:
        with connection.cursor() as cursor:
            cursor.execute(query, parameters)
            return cursor.fetchone()
    except psycopg2.Error as exc:
        raise RepositoryUnavailableError("database_query_failed") from exc


def _count(connection: PgConnection, query: str, parameters: tuple) -> int:
    row = _execute_one(connection, query, parameters)
    return int(row[0]) if row else 0


def list_ingest_runs(connection: PgConnection, limit: int, offset: int) -> tuple[list[tuple], int, date | None]:
    rows = _execute(
        connection,
        """
        SELECT id, run_type, status, started_at, finished_at, records_written, stage, error_code
        FROM ingest_runs
        ORDER BY started_at DESC, id DESC
        LIMIT %s OFFSET %s
        """,
        (limit, offset),
    )
    total = _count(connection, "SELECT COUNT(*) FROM ingest_runs", ())
    current_data_date = _execute_one(connection, "SELECT MAX(snapshot_date) FROM market_values", ())
    return rows, total, current_data_date[0] if current_data_date else None


def list_players(
    connection: PgConnection,
    limit: int,
    offset: int,
    team_id: int | None,
    position: str | None,
    search: str | None,
    sort: Literal["name", "newest"] = "name",
) -> tuple[list[tuple], int]:
    filters = "WHERE (%s IS NULL OR p.team_id = %s) AND (%s IS NULL OR p.position = %s) AND (%s IS NULL OR p.name ILIKE %s)"
    filter_parameters = (team_id, team_id, position, position, f"%{search}%" if search else None, f"%{search}%" if search else None)
    ordering = "p.first_seen_at DESC, p.id DESC" if sort == "newest" else "p.name ASC, p.id ASC"
    query = f"""
        SELECT p.id, p.comunio_player_id, p.name, p.position, p.team_id, t.name,
               mv.value_eur, p.club_name, p.total_points
        FROM players AS p
        LEFT JOIN teams AS t ON t.id = p.team_id
        LEFT JOIN LATERAL (
            SELECT value_eur FROM market_values
            WHERE player_id = p.id ORDER BY snapshot_date DESC LIMIT 1
        ) AS mv ON TRUE
        {filters}
        ORDER BY {ordering}
        LIMIT %s OFFSET %s
    """
    count_query = f"SELECT COUNT(*) FROM players AS p {filters}"
    return _execute(connection, query, filter_parameters + (limit, offset)), _count(connection, count_query, filter_parameters)


def get_player(connection: PgConnection, player_id: int) -> tuple:
    row = _execute_one(
        connection,
        """
        SELECT p.id, p.comunio_player_id, p.name, p.position, p.team_id, t.name,
               mv.value_eur, p.source, p.first_seen_at, p.last_seen_at, p.updated_at,
               p.club_name, p.total_points
        FROM players AS p
        LEFT JOIN teams AS t ON t.id = p.team_id
        LEFT JOIN LATERAL (
            SELECT value_eur FROM market_values
            WHERE player_id = p.id ORDER BY snapshot_date DESC LIMIT 1
        ) AS mv ON TRUE
        WHERE p.id = %s
        """,
        (player_id,),
    )
    if row is None:
        raise ResourceNotFoundError("player_not_found")
    return row


def get_player_points(connection: PgConnection, player_id: int, season: str) -> list[tuple]:
    if _execute_one(connection, "SELECT 1 FROM players WHERE id = %s", (player_id,)) is None:
        raise ResourceNotFoundError("player_not_found")
    return _execute(
        connection,
        "SELECT matchday, points FROM player_points WHERE player_id = %s AND season = %s",
        (player_id, season),
    )


def list_teams(connection: PgConnection, limit: int, offset: int, search: str | None, league: str | None, season: str | None) -> tuple[list[tuple], int]:
    filters = "WHERE (%s IS NULL OR t.name ILIKE %s) AND (%s IS NULL OR t.league = %s) AND (%s IS NULL OR t.season = %s)"
    parameters = (f"%{search}%" if search else None, f"%{search}%" if search else None, league, league, season, season)
    query = f"""
        SELECT t.id, t.comunio_team_id, t.name, t.league, t.season,
               COUNT(p.id)::integer
        FROM teams AS t
        LEFT JOIN players AS p ON p.team_id = t.id
        {filters}
        GROUP BY t.id
        ORDER BY t.name ASC, t.id ASC
        LIMIT %s OFFSET %s
    """
    count_query = f"SELECT COUNT(*) FROM teams AS t {filters}"
    return _execute(connection, query, parameters + (limit, offset)), _count(connection, count_query, parameters)


def get_team(connection: PgConnection, team_id: int) -> tuple:
    row = _execute_one(
        connection,
        """
        SELECT t.id, t.comunio_team_id, t.name, t.league, t.season,
               COUNT(p.id)::integer, t.updated_at
        FROM teams AS t
        LEFT JOIN players AS p ON p.team_id = t.id
        WHERE t.id = %s
        GROUP BY t.id
        """,
        (team_id,),
    )
    if row is None:
        raise ResourceNotFoundError("team_not_found")
    return row


def get_player_history(connection: PgConnection, player_id: int, from_date: date | None, to_date: date | None, limit: int) -> list[tuple]:
    if _execute_one(connection, "SELECT 1 FROM players WHERE id = %s", (player_id,)) is None:
        raise ResourceNotFoundError("player_not_found")
    return _execute(
        connection,
        """
        WITH calculated_history AS (
            SELECT current_value.snapshot_date,
                   current_value.captured_at,
                   current_value.value_eur,
                   previous_value.snapshot_date AS previous_snapshot_date,
                   previous_value.value_eur AS previous_value_eur,
                   FIRST_VALUE(current_value.snapshot_date) OVER (
                       PARTITION BY current_value.player_id
                       ORDER BY current_value.snapshot_date ASC
                   ) AS first_snapshot_date,
                   FIRST_VALUE(current_value.value_eur) OVER (
                       PARTITION BY current_value.player_id
                       ORDER BY current_value.snapshot_date ASC
                   ) AS first_value_eur
            FROM market_values AS current_value
            LEFT JOIN market_values AS previous_value
              ON previous_value.player_id = current_value.player_id
             AND previous_value.snapshot_date = current_value.snapshot_date - 1
            WHERE current_value.player_id = %s
        ), projected_history AS (
            SELECT snapshot_date,
                   captured_at,
                   value_eur,
                   previous_snapshot_date,
                   previous_value_eur,
                   value_eur - previous_value_eur AS delta_previous_day_eur,
                   first_snapshot_date,
                   first_value_eur,
                   value_eur - first_value_eur AS delta_first_eur,
                   ROUND((value_eur - previous_value_eur)::numeric * 100 / NULLIF(previous_value_eur, 0), 2) AS percent_delta_previous_day,
                   ROUND((value_eur - first_value_eur)::numeric * 100 / NULLIF(first_value_eur, 0), 2) AS percent_delta_first
            FROM calculated_history
        )
        SELECT snapshot_date, captured_at, value_eur,
               previous_snapshot_date, previous_value_eur, delta_previous_day_eur,
               first_snapshot_date, first_value_eur, delta_first_eur,
               percent_delta_previous_day, percent_delta_first
        FROM projected_history
        WHERE (%s IS NULL OR snapshot_date >= %s)
          AND (%s IS NULL OR snapshot_date <= %s)
        ORDER BY snapshot_date DESC
        LIMIT %s
        """,
        (player_id, from_date, from_date, to_date, to_date, limit),
    )


def list_transfermarket(connection: PgConnection, limit: int, offset: int, snapshot_date: date | None, listed: bool | None) -> tuple[list[tuple], int, date | None]:
    date_parameter = snapshot_date
    query = """
        SELECT p.id, p.name, p.position, p.team_id, t.name, tm.snapshot_date,
               tm.listed, tm.price_eur, tm.owner_name, p.club_name, p.total_points, mv.value_eur
        FROM transfermarket_snapshots AS tm
        JOIN players AS p ON p.id = tm.player_id
        LEFT JOIN teams AS t ON t.id = p.team_id
        LEFT JOIN LATERAL (
            SELECT value_eur FROM market_values
            WHERE player_id = p.id ORDER BY snapshot_date DESC LIMIT 1
        ) AS mv ON TRUE
        WHERE tm.snapshot_date = COALESCE(%s, (SELECT MAX(snapshot_date) FROM transfermarket_captures))
          AND (%s IS NULL OR tm.listed = %s)
        ORDER BY tm.price_eur ASC NULLS LAST, p.name ASC, p.id ASC
        LIMIT %s OFFSET %s
    """
    parameters = (date_parameter, listed, listed)
    rows = _execute(connection, query, parameters + (limit, offset))
    total = _count(
        connection,
        """
        SELECT COUNT(*) FROM transfermarket_snapshots AS tm
        WHERE tm.snapshot_date = COALESCE(%s, (SELECT MAX(snapshot_date) FROM transfermarket_captures))
          AND (%s IS NULL OR tm.listed = %s)
        """,
        parameters,
    )
    latest = _execute_one(connection, "SELECT MAX(snapshot_date) FROM transfermarket_captures", ())
    return rows, total, snapshot_date if snapshot_date is not None else (latest[0] if latest else None)