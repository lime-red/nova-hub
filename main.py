# main.py - Nova Hub with modular API structure
#
# Architecture:
# - Service API at /service/* (OAuth2 for nova_client)
# - Management API at /management/* (Session JWT for admin UI)
# - Vue.js SPA served from frontend/dist

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.api.management import management_router
from backend.api.service import service_router
from backend.core.version import __version__
from backend.core.config import get_config, init_config
from backend.core.database import get_db, get_session, init_database, refresh_planner_stats
from backend.core.middleware import AuthContextMiddleware
from backend.logging_config import get_logger, init_logging_from_config

# Initialize config on module load
config = init_config()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    # Initialize logging FIRST before any other operations
    init_logging_from_config(config._raw)
    logger = get_logger(context="startup")

    # Validate JWT secret strength before doing anything else
    from backend.core.security import validate_jwt_secret
    try:
        validate_jwt_secret(config.security.jwt_secret)
    except ValueError as e:
        logger.error(f"STARTUP ABORTED: {e}")
        sys.exit(1)

    # Where each league's game is lives in the database now. A league section
    # left in config.toml would be a second answer that could disagree.
    from backend.services.league_games import legacy_sections
    legacy = legacy_sections(config._raw)
    if legacy:
        logger.error(f"STARTUP ABORTED: config.toml still has {', '.join(legacy)}. Leagues' "
                     f"games are in the database now: run migrate_league_games.py, or delete "
                     f"the section(s)")
        sys.exit(1)

    # Initialize database
    db_path = config.database.path
    database_url = f"sqlite:///{db_path}"
    database = init_database(database_url)
    app.state.database = database
    app.state.config = config

    # The hub never migrates itself; deploy.sh does. Code running on an older
    # schema fails a page at a time, so refuse to start instead (#247). Only a
    # database ahead of the code (a rollback to an older tag) is let through.
    from backend.core.schema_check import startup_verdict
    may_start, why = startup_verdict(database)
    if not may_start:
        logger.error(f"STARTUP ABORTED: {why}")
        sys.exit(1)
    if why:
        logger.error(f"Database schema: {why}")

    # Note: Run migrations manually with: alembic upgrade head
    # Automatic migrations disabled to prevent startup hangs

    # A game reset can't survive a restart: settle any left half-done, putting
    # the game back if the hub stopped with its editor open. Nor can a new
    # league's setup: the folder it was making goes.
    from backend.services import league_setup
    from backend.services.game_reset.perform import recover
    recovery_db = get_session()
    try:
        league_setup.recover(recovery_db, config._raw)
        recover(recovery_db, config._raw)
    except Exception as e:
        logger.exception(f"Could not settle interrupted game resets: {e}")
    finally:
        recovery_db.close()

    # Check every league's game against every other's before anything runs. A
    # failure is logged, kept on the league's row for its page, and alerted; it
    # does not stop the hub or the other leagues.
    from backend.services import preflight
    preflight_db = get_session()
    try:
        failed = {k: v for k, v in preflight.run(preflight_db, config._raw).items() if v}
    except Exception as e:
        logger.exception(f"Preflight could not run: {e}")
        failed = {}
    finally:
        preflight_db.close()
    if failed:
        from backend.services.alert_service import dispatch_event
        await dispatch_event(
            "preflight_failed", f"Preflight failed at startup: {', '.join(sorted(failed))}",
            {k: "; ".join(v) for k, v in sorted(failed.items())}, config._raw)

    import asyncio

    # Honour [processing] retention_days. Runs once at startup and daily after,
    # so a hub that is restarted often still prunes exactly once per day's worth
    # of uptime rather than on every boot. See retention_service.py for why this
    # blanks bulk columns instead of deleting rows.
    app.state.retention_task = asyncio.create_task(_retention_loop(config))

    # Log each member board's League Status when it changes; see member_watch.py.
    app.state.member_watch_task = asyncio.create_task(_member_watch_loop(config))

    # BRE and FE leagues with recon_request on: the hub's game asks every board
    # for a Recon Update on a timer; see recon_request.py.
    app.state.recon_request_task = asyncio.create_task(_recon_request_loop(config))

    # Processing starts on an upload, so packets left unprocessed when the hub
    # stopped would otherwise wait for the next one.
    from backend.models.database import Packet
    from backend.services.processing_service import trigger_processing
    # First, what a run claimed and never finished with (the hub stopped
    # mid-run): back into inbound, or those packets' files are never read (#416 F4).
    from backend.services.providers.sr_games import SRGamesProvider
    claims_db = get_session()
    try:
        def committed(name, digest):
            return claims_db.query(Packet.id).filter(
                Packet.filename == name, Packet.checksum == digest,
                Packet.processed_at != None).first() is not None  # noqa: E711
        SRGamesProvider.recover_claims(config.get("server", {}).get("data_dir", "./data"),
                                       committed)
    except Exception:
        logger.exception("Could not put back abandoned claims")
    finally:
        claims_db.close()
    pending_db = get_session()
    try:
        if pending_db.query(Packet.id).filter(Packet.processed_at == None).first():
            trigger_processing()
    finally:
        pending_db.close()

    logger.info("Nova Hub started successfully")

    yield

    # Shutdown
    for name in ("retention_task", "member_watch_task", "recon_request_task"):
        task = getattr(app.state, name, None)
        if task is not None:
            task.cancel()

    logger.info("Nova Hub shutting down...")


async def _retention_loop(config):
    """Daily retention pass, then fresh query-planner statistics.

    Deliberately a plain loop rather than a scheduler dependency: a purge or an
    ANALYZE that fails must not be able to take the hub down with it.
    """
    import asyncio

    from backend.services.retention_service import from_config

    logger = get_logger(context="retention")
    while True:
        session = get_session()
        try:
            service = from_config(session, config)
            if not service.enabled:
                logger.debug("retention disabled; loop idle")
            else:
                await asyncio.to_thread(service.purge)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Retention pass failed (the hub is unaffected): {e}")
        finally:
            session.close()
        # After the purge, so the statistics describe what is left. Whether or
        # not retention is on: the planner needs them either way (#186).
        session = get_session()
        try:
            await asyncio.to_thread(refresh_planner_stats, session)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Refreshing the query planner's statistics failed: {e}")
        finally:
            session.close()
        await asyncio.sleep(24 * 60 * 60)


async def _member_watch_loop(config):
    """Every few minutes, log the member boards whose League Status changed.

    A plain loop for the retention loop's reason: a pass that fails is logged
    and the next one runs; it can never take the hub down.
    """
    import asyncio

    from backend.services import member_watch

    logger = get_logger(context="member_watch")
    seen = {}
    while True:
        session = get_session()
        try:
            seen = await asyncio.to_thread(member_watch.check, session, config._raw, seen)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Member status pass failed (the hub is unaffected): {e}")
        finally:
            session.close()
        await asyncio.sleep(member_watch.CHECK_EVERY_SECONDS)


async def _recon_request_loop(config):
    """Every minute, send the recon requests that are due.

    A plain loop for the retention loop's reason: a pass that fails is logged
    and the next one runs; it can never take the hub down.
    """
    import asyncio

    from backend.services import recon_request

    logger = get_logger(context="recon_request")
    while True:
        await asyncio.sleep(recon_request.CHECK_EVERY_SECONDS)
        session = get_session()
        try:
            await recon_request.run_due(session, config._raw)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception(f"Recon request pass failed (the hub is unaffected): {e}")
        finally:
            session.close()


# --- Service API Sub-Application ---
service_app = FastAPI(
    title="Nova Hub - Service API",
    description="""
# Service API for nova_client

This API is used by BBS clients running nova_client to:

- **Authenticate** using OAuth2 client credentials flow
- **Upload packets** generated by BRE/FE door games
- **Download packets** destined for their BBS (poll `/leagues/{league_id}/packets?unread=true`)
- **Download nodelists** for league member information

## Authentication

All endpoints except `/auth/token` require OAuth2 Bearer token authentication.

1. Request a token: `POST /service/api/v1/auth/token`, form-encoded, with
   `grant_type=client_credentials`, `client_id` and `client_secret`.
   This is the **client credentials** grant - credentials go in the request
   body, not in a Basic auth header. No scopes are used.
2. Use the token: `Authorization: Bearer <token>` header.

Tokens are JWTs and expire after `jwt_expiry_hours` (24 by default).

Note for anyone reading the generated OpenAPI schema: the security scheme is
declared as `OAuth2PasswordBearer` because that is FastAPI's helper for
extracting a bearer token from the `Authorization` header. It describes how the
token is *presented*, not how it is *obtained* - the token endpoint accepts
`client_credentials` and nothing else.

## No WebSocket

There is no WebSocket endpoint. Clients discover work by polling
`GET /service/api/v1/leagues/{league_id}/packets?unread=true`. Downloading a
packet is itself the acknowledgement: the hub marks it read when it serves it,
so it drops out of subsequent `unread=true` responses.

## Packet Naming Convention

Packets follow the format: `<league><game><source><dest>.<seq>`

- **league**: 3-digit league number (e.g., 555)
- **game**: B (BRE) or F (FE)
- **source**: 2-digit hex BBS index (01-FF)
- **dest**: 2-digit hex BBS index (01-FF)
- **seq**: 3-digit sequence number (000-999, wraps)

Example: `555B0201.001` = BRE League 555, from BBS 02 to BBS 01, sequence 1
    """,
    version=__version__,
    docs_url="/docs",
    redoc_url="/redoc",
    license_info={"name": "MIT"},
)

service_app.add_middleware(AuthContextMiddleware)
service_app.include_router(service_router, prefix="/api/v1")


# --- Management API Sub-Application ---
management_app = FastAPI(
    title="Nova Hub - Management API",
    description="""
# Management API for Sysop Administration

This API powers the Nova Hub admin dashboard and provides:

- **Session Authentication** using JWT cookies
- **Dashboard** statistics and activity feed (polled via REST)
- **Client Management** - CRUD operations for BBS clients
- **League Management** - Leagues and membership configuration
- **Processing Runs** - View processing history and logs
- **Alerts** - Sequence gap detection and resolution
- **User Management** - Admin user CRUD (admin only)

## Authentication

Uses session-based JWT stored in httpOnly cookies.

1. Login: `POST /api/v1/auth/login` with username/password
2. Cookie automatically included in subsequent requests
3. Logout: `POST /api/v1/auth/logout`
    """,
    version=__version__,
    docs_url="/docs",
    redoc_url="/redoc",
    license_info={"name": "MIT"},
)

# CORS for Vue.js dev server (development only)
if config.server.environment == "development":
    management_app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

management_app.add_middleware(AuthContextMiddleware)
management_app.include_router(management_router, prefix="/api/v1")


# --- Main Application ---
app = FastAPI(
    title="Nova Hub",
    description="""
# Nova Hub - BBS Inter-League Routing System

Modern routing hub for Solar Realms games: Barren Realms Elite (BRE) and Falcon's Eye (FE).

## API Documentation

- **Service API**: [/service/docs](/service/docs) - For nova_client (OAuth2)
- **Management API**: [/management/docs](/management/docs) - For admin UI (Session JWT)

## Features

- **Packet Routing**: Hub-and-spoke routing for BBS door game leagues
- **OAuth Authentication**: Secure client authentication for packet transfer
- **Dashboard Polling**: REST-based dashboard updates (no WebSocket)
- **Sequence Validation**: Automatic detection of missing packets
- **Web Interface**: Comprehensive sysop dashboard
    """,
    version=__version__,
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

# Mount sub-applications
app.mount("/service", service_app)
app.mount("/management", management_app)

# --- Vue.js Frontend Serving ---
FRONTEND_DIST = Path(__file__).parent / "frontend" / "dist"

# Mount static assets from Vue.js build (JS, CSS, images)
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


# Health check endpoint
@app.get("/health", tags=["System"])
async def health_check():
    """
    Health check endpoint for monitoring

    Returns system status and database connectivity
    """
    from sqlalchemy import text

    db = get_session()
    try:
        # Test database connection
        db.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception as e:
        # Logged, not returned: this endpoint needs no login, and a database
        # error can name paths and tables.
        get_logger(context="health").exception(f"Health check: database failed: {e}")
        db_status = "unhealthy"
    finally:
        db.close()

    body = {
        "status": "healthy" if db_status == "healthy" else "degraded",
        "database": db_status,
        "version": app.version,
        "apis": {
            "service": "/service/docs",
            "management": "/management/docs",
        },
    }
    # 503, so a monitor that only reads the status code sees it.
    return body if db_status == "healthy" else JSONResponse(body, status_code=503)


# API overview endpoint
@app.get("/api", tags=["System"])
async def api_overview():
    """
    API overview showing available endpoints
    """
    return {
        "nova_hub": {
            "version": app.version,
            "documentation": {
                "service_api": "/service/docs",
                "management_api": "/management/docs",
            },
            "endpoints": {
                "service": {
                    "base_url": "/service/api/v1",
                    "authentication": "OAuth2 client credentials",
                    "purpose": "BBS client packet routing",
                },
                "management": {
                    "base_url": "/management/api/v1",
                    "authentication": "Session JWT (cookie)",
                    "purpose": "Sysop administration dashboard",
                },
            },
        }
    }


# --- Files at the root of the build (#304) ---
# Vite copies frontend/public/ to the root of dist. Only these names are served
# from there: each path is built from the constant, never from the request, so
# nothing else in dist (and nothing outside it) can be reached. Without these
# routes the catch-all would answer /favicon.ico with index.html and a 200.
DIST_ROOT_FILES = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    "apple-touch-icon.png": "image/png",
}


def _dist_root_file_route(name: str, media_type: str):
    async def serve_dist_root_file():
        path = FRONTEND_DIST / name
        if not path.is_file():
            # An old or missing build: say so, rather than send the SPA as an icon.
            return Response(status_code=404)
        return FileResponse(path, media_type=media_type)

    serve_dist_root_file.__name__ = f"serve_{name.replace('.', '_').replace('-', '_')}"
    return serve_dist_root_file


for _name, _media_type in DIST_ROOT_FILES.items():
    app.add_api_route(
        f"/{_name}",
        _dist_root_file_route(_name, _media_type),
        methods=["GET"],
        include_in_schema=False,
    )


# --- SPA Catch-All Route (MUST be last) ---
@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa(request: Request, full_path: str):
    """
    Serve Vue.js SPA for all non-API routes.
    This enables Vue Router to handle client-side routing.
    Must be defined LAST to allow other routes to match first.
    """
    # Check if frontend build exists
    index_path = FRONTEND_DIST / "index.html"
    if not index_path.exists():
        # Development mode - return helpful message
        return {
            "message": "Frontend not built",
            "hint": "Run 'cd frontend && pnpm run build' to build the Vue.js frontend",
            "apis": {
                "service": "/service/docs",
                "management": "/management/docs",
            },
        }

    return FileResponse(index_path)
