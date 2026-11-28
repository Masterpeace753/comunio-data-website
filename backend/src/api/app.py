from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
import hmac
import os
import re
from typing import Annotated, Literal, TypeVar
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from psycopg2.extensions import connection as PgConnection

from . import repositories
from . import auth
from .dependencies import get_db_connection
from .errors import RepositoryUnavailableError, ResourceNotFoundError
from .schemas import (
    MarketValuePoint,
    MatchdayPoints,
    Page,
    PlayerDetail,
    PlayerHistoryResponse,
    PlayerPointsResponse,
    PlayerSummary,
    Position,
    IngestRunItem,
    IngestRunsResponse,
    IngestErrorCode,
    IngestRunStatus,
    IngestRunType,
    IngestStage,
    TeamDetail,
    TeamSummary,
    TransferMarketItem,
    TransferMarketResponse,
)
from src.secret_sources import resolve_environment_secret
from src.matchdays import MATCHDAYS, SEASON

app_env = os.getenv("APP_ENV", "dev").strip().lower()
is_production = app_env in {"prod", "production"}
IngestEnum = TypeVar("IngestEnum", bound=StrEnum)


def _load_api_proxy_secret(environment: str) -> str:
    proxy_secret = resolve_environment_secret("API_PROXY_SECRET", "API_PROXY_SECRET_FILE") or ""
    auth_arn = os.getenv("AUTH_SECRET_ARN")
    auth_file = os.getenv("AUTH_SECRET_FILE")
    if auth_arn and auth_file:
        raise RuntimeError("Configure only one of AUTH_SECRET_ARN and AUTH_SECRET_FILE")
    if environment in {"prod", "production"}:
        if not proxy_secret:
            raise RuntimeError("Production requires API_PROXY_SECRET or API_PROXY_SECRET_FILE")
        if not (auth_arn or auth_file):
            raise RuntimeError("Production requires AUTH_SECRET_ARN or AUTH_SECRET_FILE")
        if auth_file:
            try:
                # Validate file-backed auth at startup. The AWS ARN provider remains lazy.
                auth.get_auth_config()
            except ValueError:
                raise RuntimeError("Production AUTH_SECRET_FILE is invalid or unavailable") from None
    return proxy_secret


api_proxy_secret = _load_api_proxy_secret(app_env)

app = FastAPI(
    title="Comunio Data API",
    version="1.0.0",
    docs_url=None if is_production else "/docs",
    redoc_url=None if is_production else "/redoc",
    openapi_url=None if is_production else "/openapi.json",
)
Db = Annotated[PgConnection, Depends(get_db_connection)]
app.include_router(auth.router)

allowed_origins = [
    origin.strip()
    for origin in os.getenv("API_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if origin.strip()
]


def _load_vercel_preview_host_pattern() -> re.Pattern[str] | None:
    project_slug = os.getenv("API_VERCEL_PREVIEW_PROJECT_SLUG", "").strip().lower()
    team_slug = os.getenv("API_VERCEL_PREVIEW_TEAM_SLUG", "").strip().lower()
    if not project_slug and not team_slug:
        return None
    if not project_slug or not team_slug:
        raise RuntimeError(
            "Configure both API_VERCEL_PREVIEW_PROJECT_SLUG and API_VERCEL_PREVIEW_TEAM_SLUG"
        )

    slug_pattern = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    if not re.fullmatch(slug_pattern, project_slug) or not re.fullmatch(slug_pattern, team_slug):
        raise RuntimeError("Vercel preview project and team slugs must be valid URL slugs")

    return re.compile(
        rf"{re.escape(project_slug)}-git-[a-z0-9-]+-{re.escape(team_slug)}\.vercel\.app",
        re.IGNORECASE,
    )


vercel_preview_host_pattern = _load_vercel_preview_host_pattern()


def _is_allowed_origin(origin: str) -> bool:
    if origin in allowed_origins:
        return True
    if vercel_preview_host_pattern is None:
        return False

    try:
        parsed_origin = urlsplit(origin)
        hostname = parsed_origin.hostname
    except ValueError:
        return False

    return bool(
        parsed_origin.scheme == "https"
        and hostname
        and parsed_origin.netloc.casefold() == hostname.casefold()
        and not parsed_origin.path
        and not parsed_origin.query
        and not parsed_origin.fragment
        and vercel_preview_host_pattern.fullmatch(hostname)
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["Accept", "Authorization", "Content-Type"],
)


def _private_cache_headers(request: Request, response: Response) -> Response:
    if request.url.path == "/api/v1/ingest/runs":
        response.headers["Cache-Control"] = "private, no-store"
    return response


def _safe_ingest_enum(enum_type: type[IngestEnum], value: object, unknown: IngestEnum) -> IngestEnum:
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        return unknown


@app.middleware("http")
async def require_api_proxy_authentication(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("Origin")
        if not origin or not _is_allowed_origin(origin):
            return _private_cache_headers(request, JSONResponse(
                status_code=403,
                content={"code": "invalid_origin", "message": "Request origin is not allowed."},
            ))

    public_path = request.url.path == "/auth/login" or request.url.path.startswith("/health/")
    if not public_path:
        try:
            auth_config = auth.get_auth_config()
        except Exception:
            return _private_cache_headers(request, JSONResponse(
                status_code=503,
                content={"code": "authentication_unavailable", "message": "Authentication is unavailable."},
            ))
        session_token = request.cookies.get(auth.TOKEN_COOKIE_NAME)
        if not session_token or not auth.validate_access_token(session_token, auth_config.jwt_secret):
            return _private_cache_headers(request, JSONResponse(
                status_code=401,
                content={"code": "unauthorized", "message": "Authentication required."},
                headers={"WWW-Authenticate": "Bearer"},
            ))

    if request.url.path.startswith(("/api/v1/", "/auth/")):
        authorization = request.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        if api_proxy_secret and (scheme.lower() != "bearer" or not hmac.compare_digest(token, api_proxy_secret)):
            return _private_cache_headers(
                request,
                JSONResponse(status_code=401, content={"code": "api_unauthorized", "message": "Authentication required."}),
            )
    return _private_cache_headers(request, await call_next(request))


@app.exception_handler(RepositoryUnavailableError)
async def database_error_handler(_request: Request, _exc: RepositoryUnavailableError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"code": "api_database_unavailable", "message": "Database is not ready."})


@app.exception_handler(ResourceNotFoundError)
async def not_found_handler(_request: Request, exc: ResourceNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"code": str(exc), "message": "Resource not found."})


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
def ready(connection: Db) -> dict[str, str]:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as exc:
        raise RepositoryUnavailableError("database_not_ready") from exc
    return {"status": "ready"}


@app.get(
    "/api/v1/ingest/runs",
    response_model=IngestRunsResponse,
    responses={503: {"description": "Database unavailable"}},
)
def ingest_runs(
    connection: Db,
    _username: Annotated[str, Depends(auth.require_authenticated_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IngestRunsResponse:
    """List database-registered ingest runs; this is not an invocation audit log."""
    rows, total, current_data_date = repositories.list_ingest_runs(connection, limit, offset)
    return IngestRunsResponse(
        current_data_date=current_data_date,
        items=[
            IngestRunItem(
                id=row[0],
                run_type=_safe_ingest_enum(IngestRunType, row[1], IngestRunType.UNKNOWN),
                status=_safe_ingest_enum(IngestRunStatus, row[2], IngestRunStatus.UNKNOWN),
                started_at=row[3],
                finished_at=row[4],
                records_written=row[5],
                stage=IngestStage(row[6]) if row[6] in {item.value for item in IngestStage} else None,
                error_code=(
                    IngestErrorCode(row[7])
                    if row[7] in {item.value for item in IngestErrorCode}
                    else IngestErrorCode.UNEXPECTED_ERROR if row[7] is not None else None
                ),
            )
            for row in rows
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


@app.get("/api/v1/players", response_model=Page[PlayerSummary])
def players(
    connection: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    team_id: Annotated[int | None, Query(gt=0)] = None,
    position: Position | None = None,
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    sort: Literal["name", "newest"] = "name",
) -> Page[PlayerSummary]:
    rows, total = repositories.list_players(connection, limit, offset, team_id, position.value if position else None, search, sort)
    items = [PlayerSummary(id=row[0], comunio_player_id=row[1], name=row[2], position=row[3], team_id=row[4], team_name=row[5], current_value_eur=row[6], club_name=row[7], total_points=row[8]) for row in rows]
    return Page(items=items, limit=limit, offset=offset, total=total)


@app.get("/api/v1/players/{player_id}", response_model=PlayerDetail)
def player(player_id: int, connection: Db) -> PlayerDetail:
    row = repositories.get_player(connection, player_id)
    return PlayerDetail(id=row[0], comunio_player_id=row[1], name=row[2], position=row[3], team_id=row[4], team_name=row[5], current_value_eur=row[6], source=row[7], first_seen_at=row[8], last_seen_at=row[9], updated_at=row[10], club_name=row[11], total_points=row[12])


@app.get(
    "/api/v1/players/{player_id}/history",
    response_model=PlayerHistoryResponse,
    responses={
        400: {"description": "Invalid date range"},
        404: {"description": "Player not found"},
        503: {"description": "Database unavailable"},
    },
)
def player_history(
    player_id: int,
    connection: Db,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: Annotated[int, Query(ge=1, le=366)] = 90,
) -> PlayerHistoryResponse:
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=400, detail={"code": "invalid_date_range", "message": "from_date must not be after to_date."})
    rows = repositories.get_player_history(connection, player_id, from_date, to_date, limit)
    return PlayerHistoryResponse(
        player_id=player_id,
        from_date=from_date,
        to_date=to_date,
        items=[
            MarketValuePoint(
                snapshot_date=row[0],
                captured_at=row[1],
                value_eur=row[2],
                previous_snapshot_date=row[3],
                previous_value_eur=row[4],
                delta_previous_day_eur=row[5],
                first_snapshot_date=row[6],
                first_value_eur=row[7],
                delta_first_eur=row[8],
                percent_delta_previous_day=row[9],
                percent_delta_first=row[10],
            )
            for row in rows
        ],
    )


@app.get(
    "/api/v1/players/{player_id}/points",
    response_model=PlayerPointsResponse,
    responses={404: {"description": "Player not found"}, 503: {"description": "Database unavailable"}},
)
def player_points(player_id: int, connection: Db) -> PlayerPointsResponse:
    points_by_matchday = dict(repositories.get_player_points(connection, player_id, SEASON))
    today = datetime.now(UTC).date()
    return PlayerPointsResponse(
        player_id=player_id,
        season=SEASON,
        items=[
            MatchdayPoints(matchday=index, points=points_by_matchday.get(index))
            for index, (_, end) in enumerate(MATCHDAYS, 1)
            if end < today
        ],
    )


@app.get("/api/v1/teams", response_model=Page[TeamSummary])
def teams(
    connection: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    league: Annotated[str | None, Query(max_length=100)] = None,
    season: Annotated[str | None, Query(max_length=30)] = None,
) -> Page[TeamSummary]:
    rows, total = repositories.list_teams(connection, limit, offset, search, league, season)
    items = [TeamSummary(id=row[0], comunio_team_id=row[1], name=row[2], league=row[3], season=row[4], player_count=row[5]) for row in rows]
    return Page(items=items, limit=limit, offset=offset, total=total)


@app.get("/api/v1/teams/{team_id}", response_model=TeamDetail)
def team(team_id: int, connection: Db) -> TeamDetail:
    row = repositories.get_team(connection, team_id)
    return TeamDetail(id=row[0], comunio_team_id=row[1], name=row[2], league=row[3], season=row[4], player_count=row[5], updated_at=row[6])


@app.get("/api/v1/transfermarket", response_model=TransferMarketResponse)
def transfermarket(
    connection: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    snapshot_date: date | None = None,
    listed: bool | None = None,
) -> TransferMarketResponse:
    rows, total, latest = repositories.list_transfermarket(connection, limit, offset, snapshot_date, listed)
    items = [TransferMarketItem(player_id=row[0], player_name=row[1], position=row[2], team_id=row[3], team_name=row[4], snapshot_date=row[5], listed=row[6], price_eur=row[7], owner_name=row[8], club_name=row[9], total_points=row[10], current_value_eur=row[11]) for row in rows]
    return TransferMarketResponse(items=items, snapshot_date=latest, limit=limit, offset=offset, total=total)