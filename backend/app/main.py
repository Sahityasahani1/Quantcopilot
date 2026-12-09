from contextlib import asynccontextmanager
from typing import AsyncGenerator, Dict, Any
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from app.config import settings
from app.database import init_db_pools, close_db_pools, get_pg_pool, get_redis_client
from app.auth.middleware import AuthGateMiddleware
from app.observability import METRICS, MetricsMiddleware, configure_structured_logging
from app.routers import portfolio, websocket, nse_market, fno, strategy, auth, orders, risk
from app.schemas import SystemHealthSchema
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

@app.get("/health", response_model=SystemHealthSchema)
@app.get("/health/ready", response_model=SystemHealthSchema)
async def health_check() -> SystemHealthSchema:
    pg_pool = await get_pg_pool()
    redis_client = await get_redis_client()
    return SystemHealthSchema(
        status="HEALTHY",
        postgres_connected=pg_pool is not None,
        redis_connected=redis_client is not None,
        version=settings.VERSION
    )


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
