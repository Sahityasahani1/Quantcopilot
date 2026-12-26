from contextlib import asynccontextmanager
from typing import AsyncGenerator, Dict, Any, Optional
import asyncio

from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from app.config import settings
from app.database import init_db_pools, close_db_pools, get_pg_pool, get_redis_client
from app.auth.middleware import AuthGateMiddleware
from app.observability import METRICS, MetricsMiddleware, configure_structured_logging
from app.routers import portfolio, websocket, nse_market, fno, strategy, auth, orders, risk
from app.schemas import SystemHealthSchema, IndianMarketPayloadSchema
from app.services.news_scheduler import news_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    configure_structured_logging()
    settings.validate_production_settings()
    await init_db_pools()
    await news_scheduler.start()
    await websocket.manager.start_redis_consumer()
    yield
    await websocket.manager.stop_redis_consumer()
    await news_scheduler.stop()
    await close_db_pools()


app: FastAPI = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan
)

app.add_middleware(MetricsMiddleware)
app.add_middleware(AuthGateMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials="*" not in settings.CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

app.include_router(auth.router, prefix=settings.API_V1_STR)
app.include_router(orders.router, prefix=settings.API_V1_STR)
app.include_router(risk.router, prefix=settings.API_V1_STR)
app.include_router(portfolio.router, prefix=settings.API_V1_STR)
app.include_router(nse_market.router, prefix=settings.API_V1_STR)
app.include_router(fno.router, prefix=settings.API_V1_STR)
app.include_router(strategy.router, prefix=settings.API_V1_STR)
app.include_router(websocket.router)


@app.get(f"{settings.API_V1_STR}/market/tickers", response_model=IndianMarketPayloadSchema, tags=["Market Alias"])
async def market_tickers_alias(
    exchange: Optional[str] = None,
    redis_client = Depends(get_redis_client)
) -> IndianMarketPayloadSchema:
    """Compatibility alias route mapping /market/tickers to /nse/tickers."""
    return await nse_market.get_indian_market_tickers(exchange=exchange, redis_client=redis_client)


async def _probe_dependencies() -> SystemHealthSchema:
    pg_pool = await get_pg_pool()
    redis_client = await get_redis_client()

    postgres_connected = False
    if pg_pool is not None:
        try:
            postgres_connected = int(await asyncio.wait_for(pg_pool.fetchval("SELECT 1"), timeout=1.5)) == 1
        except Exception:
            postgres_connected = False

    redis_connected = False
    if redis_client is not None:
        try:
            redis_connected = bool(await asyncio.wait_for(redis_client.ping(), timeout=1.5))
        except Exception:
            redis_connected = False

    return SystemHealthSchema(
        status="HEALTHY" if postgres_connected and redis_connected else "DEGRADED",
        postgres_connected=postgres_connected,
        redis_connected=redis_connected,
        version=settings.VERSION,
    )


@app.get("/health", response_model=SystemHealthSchema)
async def health_check() -> SystemHealthSchema:
    """Dashboard health summary; returns 200 with HEALTHY or DEGRADED status."""
    return await _probe_dependencies()


@app.get(
    "/health/ready",
    response_model=SystemHealthSchema,
    responses={503: {"model": SystemHealthSchema}},
)
async def readiness_check():
    """Readiness probe; returns 503 when PostgreSQL or Redis is unavailable."""
    payload = await _probe_dependencies()
    if payload.status != "HEALTHY":
        return JSONResponse(status_code=503, content=payload.model_dump())
    return payload


@app.get("/health/live")
async def liveness_check() -> Dict[str, str]:
    return {"status": "ALIVE", "version": settings.VERSION}


@app.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics() -> str:
    return METRICS.render_prometheus()


if __name__ == "__main__":
    import os
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=os.getenv("UVICORN_HOST", "127.0.0.1"),
        port=int(os.getenv("UVICORN_PORT", "8000")),
        reload=settings.ENVIRONMENT == "development",
    )
