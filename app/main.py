"""MEZA & SALT API — modular monolith entrypoint (docs/04)."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.errors import register_error_handlers

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.db import create_all

    create_all()  # dev/test convenience; production schema comes from Alembic
    log.info("database ready (%s)", app.title)

    task = None
    if os.environ.get("DISPATCH_WORKER", "1") != "0":
        task = asyncio.create_task(_dispatch_worker())
        log.info("dispatch worker started (sweep every %ss)", DISPATCH_SWEEP_SECONDS)

    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


DISPATCH_SWEEP_SECONDS = 15


def _dispatch_sweep() -> int:
    """One pass: expire stale offers and re-offer, keeping every order moving."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.orders import Order
    from app.services import dispatch as dispatch_svc

    touched = 0
    with SessionLocal() as db:
        try:
            orders = db.execute(
                select(Order).where(Order.status.in_(list(dispatch_svc.DISPATCHABLE)))
            ).scalars().all()
            for order in orders:
                if dispatch_svc.active_assignment_for_order(db, order.id):
                    continue
                result = dispatch_svc.tick(db, order.id)
                if result in {"redispatched", "alerted"}:
                    touched += 1
            db.commit()
        except Exception:  # one bad order must not stop the sweep
            db.rollback()
            log.exception("dispatch sweep failed")
    return touched


async def _dispatch_worker() -> None:
    # to_thread keeps the SQLAlchemy (blocking) work off the event loop
    while True:
        await asyncio.sleep(DISPATCH_SWEEP_SECONDS)
        try:
            count = await asyncio.to_thread(_dispatch_sweep)
            if count:
                log.info("dispatch sweep re-offered %s order(s)", count)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dispatch worker error")


def create_app() -> FastAPI:
    app = FastAPI(
        title="MEZA & SALT API",
        version="1.0.0",
        description="Multi-branch restaurant & delivery platform (Kisementi, KTL Kyanja, Palm Village Kansanga).",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # dev; tighten per-origin in production deployment
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_error_handlers(app)

    @app.middleware("http")
    async def _no_stale_assets(request, call_next):
        """Dev: never let the browser hold a stale client bundle/CSS."""
        response = await call_next(request)
        from app.config import get_settings

        if request.url.path.startswith("/static") and get_settings().app_env != "production":
            # Revalidate rather than re-download: the ETag turns a repeat visit into
            # a 304, while an edited file still reaches the browser immediately.
            response.headers["Cache-Control"] = "no-cache"
        return response

    from app.routers import (
        addresses,
        auth,
        branches,
        cart,
        catalog,
        content,
        dispatch,
        misc,
        orders,
        payments,
        realtime,
        search,
    )

    for mod in (auth, addresses, branches, catalog, cart, orders, dispatch, payments, misc, content, search):
        app.include_router(mod.router)
    app.include_router(realtime.router)

    @app.get("/health", tags=["ops"])
    def health():
        from app.config import get_settings

        s = get_settings()
        return {
            "status": "ok",
            "env": s.app_env,
            "payments_mode": "mtn_live" if s.mtn_subscription_key else "stub",
            "database": s.database_url.split("://")[0],
        }

    # Web client (customer menu/checkout, kitchen board, rider console, owner view)
    static_dir = Path(__file__).resolve().parent / "static"

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        """Root-scoped service worker: it must cache the app shell at "/"."""
        response = FileResponse(static_dir / "sw.js", media_type="application/javascript")
        response.headers["Service-Worker-Allowed"] = "/"
        response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", include_in_schema=False)
    def root():
        return FileResponse(static_dir / "index.html")

    return app


app = create_app()
