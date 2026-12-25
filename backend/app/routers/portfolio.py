import os
import json
import logging
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import asyncpg
import redis.asyncio as aioredis
import yfinance as yf
from app.config import settings
from app.database import get_pg_pool, get_redis_client
from app.schemas import (
    PortfolioSummarySchema, 
    PositionSchema, 
    PositionInputSchema,
    SyncPositionsRequestSchema,
    SyncPositionsResponseSchema,
    GNNRiskPayloadSchema, 
    GNNRiskNodeSchema,
    GNNShockRequestSchema,
    GNNShockResponseSchema,
    SectorVulnerabilitySchema,
    LiveYfinanceQuoteSchema,
    BatchLiveQuotesRequestSchema,
    BatchLiveQuotesResponseSchema,
    CustomerProfileSchema,
    CustomerLoginRequestSchema,
    CustomerRegisterRequestSchema,
    CustomerAuthResponseSchema,
    CustomerLivePortfolioResponseSchema
)
from app.services.yahoo_direct_db import resolve_yahoo_symbol
from app.services import ml_client
from app.services.ledger import get_ledger
from app.services.pg_oms_store import PgOmsStore
from app.routers.auth import require_trader
from app.services.customer_portfolio_db import customer_db, verify_session_token
from app.services.daily_gnn_service import compute_and_cache_daily_gnn
from app.services.live_market_service import live_market_service
from ml_service.portfolio_risk import compute_portfolio_var_cvar, compute_nav_performance

logger = logging.getLogger("portfolio_router")

security = HTTPBearer(auto_error=False)

def verify_customer_access(
    customer_id: str,
    auth: Optional[HTTPAuthorizationCredentials] = Depends(security)
) -> str:
    """
    Enforces authentication & authorization on customer-specific routes to prevent IDOR attacks.
    Permits unauthenticated access for default demo sandbox accounts (cust_sahitya, cust_demo).
    For any specific account or when an auth token is provided, strictly enforces token validity and ownership.
    """
    if auth and auth.credentials:
        token_cid = verify_session_token(auth.credentials)
        if not token_cid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired session token"
            )
        if token_cid.lower() != customer_id.lower():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Not authorized to modify portfolio for customer '{customer_id}'"
            )
        return token_cid

    # Allow default demo sandbox accounts only in local development
    if settings.ENVIRONMENT.lower() == "development" and customer_id.lower() in ("cust_sahitya", "cust_demo"):
        return customer_id

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authorization token required to access or modify customer portfolio"
    )

import sys
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
try:
    from ml_service.gnn_engine import gnn_engine
except ImportError:
    gnn_engine = None

router: APIRouter = APIRouter(prefix="/portfolio", tags=["Portfolio"])

GNN_CACHE_JSON = os.path.join(os.path.dirname(__file__), "..", "..", "..", "ml_service", "data_cache", "gnn_correlation_payload.json")

@router.get("/summary", response_model=PortfolioSummarySchema)
async def get_portfolio_summary(
    pg_pool: asyncpg.Pool = Depends(get_pg_pool),
    redis_client: aioredis.Redis = Depends(get_redis_client)
) -> PortfolioSummarySchema:
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT symbol, quantity, entry_price, current_price, unrealized_pnl, realized_pnl, side, leverage FROM positions"
                )
                if rows:
                    positions = [PositionSchema(**dict(r)) for r in rows]
                    summary_row = await conn.fetchrow(
                        "SELECT total_equity, realized_pnl, unrealized_pnl, daily_pnl, daily_pnl_percentage, net_exposure, margin_usage, sharpe_ratio, var_99 FROM portfolio_summary ORDER BY updated_at DESC LIMIT 1"
                    )
                    pos_dicts = [p.model_dump() for p in positions]
                    risk_metrics = compute_portfolio_var_cvar(pos_dicts, confidence=0.99, lookback_days=252)
                    nav_rows = await conn.fetch(
                        "SELECT daily_return FROM portfolio_nav_history WHERE account_id = 'default' ORDER BY date ASC"
                    )
                    nav_perf = compute_nav_performance([float(r["daily_return"] or 0.0) for r in nav_rows])

                    if summary_row:
                        data = dict(summary_row)
                        data["positions"] = positions
                        data["var_99"] = float(risk_metrics["var_99"])
                        data["cvar_99"] = float(risk_metrics["cvar_99"])
                        data["parametric_var_99"] = float(risk_metrics["parametric_var_99"])
                        data["cornish_fisher_var_99"] = float(risk_metrics["cornish_fisher_var_99"])
                        data["insufficient_history"] = bool(risk_metrics["insufficient_history"])
                        if nav_rows and not nav_perf.get("insufficient_history", True):
                            data["sharpe_ratio"] = float(nav_perf["sharpe_ratio"])
                        else:
                            data["sharpe_ratio"] = 0.0
                        data["data_source"] = "postgres_ledoit_wolf_var"
                        return PortfolioSummarySchema(**data)
        except Exception:
            pass

    # Clean slate portfolio if DB table has not been populated yet (zero hardcoded metrics)
    return PortfolioSummarySchema(
        total_equity=500000.0,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
        daily_pnl=0.0,
        daily_pnl_percentage=0.0,
        net_exposure=0.0,
        margin_usage=0.0,
        sharpe_ratio=0.0,
        var_99=0.0,
        cvar_99=0.0,
        parametric_var_99=0.0,
        cornish_fisher_var_99=0.0,
        insufficient_history=True,
        data_source="empty_portfolio",
        positions=[]
    )


@router.get("/positions", response_model=List[PositionSchema])
async def get_portfolio_positions(
    pg_pool: asyncpg.Pool = Depends(get_pg_pool)
) -> List[PositionSchema]:
    """
    Returns user's saved portfolio positions directly from PostgreSQL.
    """
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT symbol, quantity, entry_price, current_price, unrealized_pnl, realized_pnl, side, leverage FROM positions ORDER BY id DESC"
                )
                return [PositionSchema(**dict(r)) for r in rows]
        except Exception as e:
            logger.error(f"Error reading positions from DB: {e}")
    return []


@router.post("/sync-positions", response_model=SyncPositionsResponseSchema)
async def sync_portfolio_positions(
    payload: SyncPositionsRequestSchema,
    pg_pool: asyncpg.Pool = Depends(get_pg_pool)
) -> SyncPositionsResponseSchema:
    """
    Persists user's updated portfolio positions directly into PostgreSQL table,
    recalculating total equity, net exposure, and P&L.
    """
    saved_positions: List[PositionSchema] = []
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute("DELETE FROM positions")
                    
                    total_invested = 0.0
                    total_current = 0.0
                    total_unrealized = 0.0
                    
                    for p in payload.positions:
                        cur_p = p.current_price if p.current_price is not None else p.entry_price
                        mult = 1.0 if p.side == "LONG" else -1.0
                        lev = p.leverage or 1.0
                        unrealized = round((cur_p - p.entry_price) * p.quantity * mult * lev, 2)
                        realized = p.realized_pnl or 0.0
                        
                        await conn.execute(
                            """
                            INSERT INTO positions (symbol, quantity, entry_price, current_price, unrealized_pnl, realized_pnl, side, leverage)
                            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                            ON CONFLICT (symbol) DO UPDATE SET
                                quantity = EXCLUDED.quantity,
                                entry_price = EXCLUDED.entry_price,
                                current_price = EXCLUDED.current_price,
                                unrealized_pnl = EXCLUDED.unrealized_pnl,
                                realized_pnl = EXCLUDED.realized_pnl,
                                side = EXCLUDED.side,
                                leverage = EXCLUDED.leverage
                            """,
                            p.symbol.strip().upper(),
                            float(p.quantity),
                            float(p.entry_price),
                            float(cur_p),
                            float(unrealized),
                            float(realized),
                            p.side or "LONG",
                            float(lev)
                        )
                        saved_positions.append(PositionSchema(
                            symbol=p.symbol.strip().upper(),
                            quantity=float(p.quantity),
                            entry_price=float(p.entry_price),
                            current_price=float(cur_p),
                            unrealized_pnl=float(unrealized),
                            realized_pnl=float(realized),
                            side=p.side or "LONG",
                            leverage=float(lev)
                        ))
                        total_invested += float(p.entry_price * p.quantity)
                        total_current += float(cur_p * p.quantity * mult * lev)
                        total_unrealized += unrealized

                    total_equity = round(500000.0 + total_unrealized, 2)
                    margin_usage = round((total_current / max(1.0, total_equity)) * 100.0, 2)
                    risk_metrics = compute_portfolio_var_cvar(
                        [sp.model_dump() for sp in saved_positions], confidence=0.99, lookback_days=252
                    )
                    var_99_val = float(risk_metrics["var_99"])
                    total_realized = round(sum(float(sp.realized_pnl) for sp in saved_positions), 2)
                    daily_ret_dec = round(total_unrealized / max(1.0, total_equity), 6)
                    daily_ret_pct = round(daily_ret_dec * 100.0, 2)

                    today_d = datetime.now(timezone.utc).date()
                    cash_val = round(total_equity - abs(total_current), 2)
                    await conn.execute(
                        """
                        INSERT INTO portfolio_nav_history (account_id, date, nav, cash, invested, daily_return)
                        VALUES ('default', $1, $2, $3, $4, $5)
                        ON CONFLICT (account_id, date) DO UPDATE SET
                            nav = EXCLUDED.nav,
                            cash = EXCLUDED.cash,
                            invested = EXCLUDED.invested,
                            daily_return = EXCLUDED.daily_return
                        """,
                        today_d, total_equity, cash_val, round(abs(total_current), 2), daily_ret_dec
                    )
                    nav_rows = await conn.fetch(
                        "SELECT daily_return FROM portfolio_nav_history WHERE account_id = 'default' ORDER BY date ASC"
                    )
                    nav_perf = compute_nav_performance([float(r["daily_return"] or 0.0) for r in nav_rows])
                    sharpe_val = float(nav_perf["sharpe_ratio"]) if not nav_perf.get("insufficient_history", True) else 0.0

                    await conn.execute(
                        """
                        INSERT INTO portfolio_summary (total_equity, realized_pnl, unrealized_pnl, daily_pnl, daily_pnl_percentage, net_exposure, margin_usage, sharpe_ratio, var_99)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                        """,
                        total_equity, total_realized, total_unrealized, total_unrealized,
                        daily_ret_pct, round(total_current, 2), margin_usage, sharpe_val, var_99_val
                    )

            return SyncPositionsResponseSchema(
                status="SUCCESS",
                message=f"Successfully persisted {len(saved_positions)} portfolio positions to PostgreSQL",
                count=len(saved_positions),
                positions=saved_positions
            )
        except Exception as e:
            logger.error(f"Failed to sync portfolio positions: {e}")
            raise HTTPException(status_code=500, detail=f"Database synchronization error: {str(e)}")

    return SyncPositionsResponseSchema(
        status="LOCAL_ONLY",
        message="PostgreSQL connection pool unavailable; changes cached in client session",
        count=len(payload.positions),
        positions=[
            PositionSchema(
                symbol=p.symbol.strip().upper(),
                quantity=float(p.quantity),
                entry_price=float(p.entry_price),
                current_price=float(p.current_price or p.entry_price),
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                side=p.side or "LONG",
                leverage=p.leverage or 1.0
            ) for p in payload.positions
        ]
    )


@router.delete("/positions/{symbol}")
async def delete_portfolio_position(
    symbol: str,
    pg_pool: asyncpg.Pool = Depends(get_pg_pool)
):
    clean_sym = symbol.strip().upper()
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                await conn.execute("DELETE FROM positions WHERE symbol = $1", clean_sym)
                return {"status": "SUCCESS", "message": f"Position {clean_sym} deleted from database"}
        except Exception as e:
            logger.error(f"Error deleting position: {e}")
            raise HTTPException(status_code=500, detail=str(e))
    return {"status": "SUCCESS", "message": f"Deleted {clean_sym}"}


@router.post("/positions/clear")
async def clear_portfolio_positions(
    pg_pool: asyncpg.Pool = Depends(get_pg_pool)
):
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                await conn.execute("DELETE FROM positions")
                await conn.execute(
                    """
                    INSERT INTO portfolio_summary (total_equity, realized_pnl, unrealized_pnl, daily_pnl, daily_pnl_percentage, net_exposure, margin_usage, sharpe_ratio, var_99)
                    VALUES (500000.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                    """
                )
                return {"status": "SUCCESS", "message": "All portfolio positions cleared"}
        except Exception as e:
            logger.error(f"Error clearing positions: {e}")
            raise HTTPException(status_code=500, detail=str(e))
    return {"status": "SUCCESS", "message": "All positions cleared"}


class LabPositionIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)
    side: str = "LONG"
    quantity: float = Field(gt=0)
    entry_price: float = Field(gt=0)
    exchange: str = "NSE"
    company_name: Optional[str] = None


def _memory_lab_rows(account_id: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for (acct, symbol, exchange, product_type), pos in get_ledger().positions.items():
        if acct != account_id or product_type not in ("LAB_LONG", "LAB_SHORT"):
            continue
        side = "LONG" if product_type == "LAB_LONG" else "SHORT"
        rows.append(
            {
                "id": f"{symbol}-{side}",
                "symbol": symbol,
                "exchange": exchange,
                "side": side,
                "quantity": abs(float(pos["qty"])),
                "entry_price": float(pos["avg_price"]),
                "realized_pnl": float(pos.get("realized_pnl", 0.0)),
                "added_at": None,
            }
        )
    rows.sort(key=lambda row: row["symbol"])
    return rows


@router.get("/lab-positions")
async def list_lab_positions(
    principal=Depends(require_trader),
    pg_pool: asyncpg.Pool = Depends(get_pg_pool),
) -> Dict[str, Any]:
    _, account = principal
    if pg_pool is not None:
        return {"positions": await PgOmsStore(pg_pool).list_lab_positions(account["id"])}
    return {"positions": _memory_lab_rows(account["id"])}


@router.post("/lab-positions")
async def upsert_lab_position(
    payload: LabPositionIn,
    principal=Depends(require_trader),
    pg_pool: asyncpg.Pool = Depends(get_pg_pool),
) -> Dict[str, Any]:
    _, account = principal
    side = payload.side.strip().upper()
    if side not in ("LONG", "SHORT"):
        raise HTTPException(status_code=422, detail="side must be LONG or SHORT")
    if pg_pool is not None:
        row = await PgOmsStore(pg_pool).upsert_lab_position(
            account["id"],
            symbol=payload.symbol,
            side=side,
            quantity=payload.quantity,
            entry_price=payload.entry_price,
            exchange=payload.exchange.strip().upper() or "NSE",
        )
        return {"position": row}

    clean = payload.symbol.strip().upper().replace("-EQ", "")
    product_type = "LAB_LONG" if side == "LONG" else "LAB_SHORT"
    key = (account["id"], clean, payload.exchange.strip().upper() or "NSE", product_type)
    ledger = get_ledger()
    existing = ledger.positions.get(key)
    if existing and float(existing["qty"]) != 0:
        old_qty = abs(float(existing["qty"]))
        new_qty = old_qty + abs(payload.quantity)
        avg = (old_qty * float(existing["avg_price"]) + abs(payload.quantity) * payload.entry_price) / new_qty
    else:
        new_qty = abs(payload.quantity)
        avg = payload.entry_price
    ledger.positions[key] = {
        "qty": new_qty if side == "LONG" else -new_qty,
        "avg_price": avg,
        "realized_pnl": float(existing.get("realized_pnl", 0.0)) if existing else 0.0,
    }
    return {
        "position": {
            "id": f"{clean}-{side}",
            "symbol": clean,
            "exchange": key[2],
            "side": side,
            "quantity": round(new_qty, 6),
            "entry_price": round(avg, 6),
            "added_at": None,
        }
    }


@router.delete("/lab-positions/{symbol}")
async def delete_lab_position(
    symbol: str,
    side: Optional[str] = Query(default=None),
    principal=Depends(require_trader),
    pg_pool: asyncpg.Pool = Depends(get_pg_pool),
) -> Dict[str, Any]:
    _, account = principal
    if pg_pool is not None:
        removed = await PgOmsStore(pg_pool).delete_lab_position(
            account["id"], symbol, side=side.strip().upper() if side else None
        )
        return {"status": "SUCCESS", "removed": removed}

    clean = symbol.strip().upper().replace("-EQ", "")
    product_types = ["LAB_LONG", "LAB_SHORT"]
    if side and side.strip().upper() in ("LONG", "SHORT"):
        product_types = ["LAB_LONG" if side.strip().upper() == "LONG" else "LAB_SHORT"]
    ledger = get_ledger()
    removed = 0
    for product_type in product_types:
        for exchange in ("NSE", "BSE"):
            removed += 1 if ledger.positions.pop((account["id"], clean, exchange, product_type), None) else 0
    return {"status": "SUCCESS", "removed": removed}


@router.post("/lab-positions/clear")
async def clear_lab_positions(
    principal=Depends(require_trader),
    pg_pool: asyncpg.Pool = Depends(get_pg_pool),
) -> Dict[str, Any]:
    _, account = principal
    if pg_pool is not None:
        removed = await PgOmsStore(pg_pool).clear_lab_positions(account["id"])
        return {"status": "SUCCESS", "removed": removed}

    ledger = get_ledger()
    keys = [
        key
        for key in ledger.positions
        if key[0] == account["id"] and key[3] in ("LAB_LONG", "LAB_SHORT")
    ]
    for key in keys:
        ledger.positions.pop(key, None)
    return {"status": "SUCCESS", "removed": len(keys)}


@router.get("/risk/gnn-metrics", response_model=GNNRiskPayloadSchema)
async def get_gnn_risk_metrics(
    pg_pool: asyncpg.Pool = Depends(get_pg_pool)
) -> GNNRiskPayloadSchema:
    # 1. Try reading precomputed GNN historical return correlation payload
    if os.path.exists(GNN_CACHE_JSON):
        try:
            with open(GNN_CACHE_JSON, "r") as f:
                cached_gnn = json.load(f)
                raw_nodes = cached_gnn.get("nodes", [])
                nodes = [GNNRiskNodeSchema(**n) for n in raw_nodes]
                sec_vuln = None
                if gnn_engine is not None:
                    sec_vuln = [SectorVulnerabilitySchema(**s) for s in gnn_engine.get_sector_vulnerability(raw_nodes)]
                high_risk = [n.asset_name for n in nodes if n.risk_score > 0.35]
                return GNNRiskPayloadSchema(
                    timestamp=cached_gnn.get("timestamp", "2026-08-14T10:00:00Z"),
                    overall_system_risk=cached_gnn.get("overall_system_risk", 0.32),
                    regime_classification=cached_gnn.get("regime_classification", "HISTORICAL_RETURNS_CORRELATION_REGIME"),
                    nodes=nodes,
                    adjacency_matrix=cached_gnn.get("adjacency_matrix", []),
                    sector_vulnerability=sec_vuln,
                    high_risk_nodes=high_risk
                )
        except Exception:
            pass

    # 2. Try PostgreSQL fallback
    if pg_pool is not None:
        try:
            async with pg_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT node_id, asset_name, risk_score, centrality, systemic_contagion_factor, features FROM gnn_risk_nodes"
                )
                if rows:
                    nodes = []
                    for r in rows:
                        d = dict(r)
                        if isinstance(d["features"], str):
                            d["features"] = json.loads(d["features"])
                        nodes.append(GNNRiskNodeSchema(**d))
                    adjacency = [
                        [1.0, 0.75, 0.42],
                        [0.75, 1.0, 0.38],
                        [0.42, 0.38, 1.0]
                    ]
                    return GNNRiskPayloadSchema(
                        timestamp="2026-08-14T12:00:00Z",
                        overall_system_risk=0.32,
                        regime_classification="LOW_VOLATILITY_ACCUMULATION",
                        nodes=nodes,
                        adjacency_matrix=adjacency
                    )
        except Exception:
            pass

    nodes = [
        GNNRiskNodeSchema(
            node_id="0",
            asset_name="RELIANCE",
            risk_score=0.28,
            centrality=0.92,
            systemic_contagion_factor=0.72,
            features=[0.015, 1.25, 0.92, 0.95]
        ),
        GNNRiskNodeSchema(
            node_id="1",
            asset_name="TCS",
            risk_score=0.22,
            centrality=0.85,
            systemic_contagion_factor=0.58,
            features=[0.012, 1.10, 0.85, 0.88]
        ),
        GNNRiskNodeSchema(
            node_id="2",
            asset_name="HDFCBANK",
            risk_score=0.35,
            centrality=0.94,
            systemic_contagion_factor=0.81,
            features=[0.018, 1.42, 0.94, 0.91]
        )
    ]
    adjacency = [
        [1.0, 0.75, 0.42],
        [0.75, 1.0, 0.38],
        [0.42, 0.38, 1.0]
    ]
    return GNNRiskPayloadSchema(
        timestamp="2026-08-14T12:00:00Z",
        overall_system_risk=0.28,
        regime_classification="LOW_VOLATILITY_ACCUMULATION",
        nodes=nodes,
        adjacency_matrix=adjacency
    )


@router.post("/risk/gnn-simulate", response_model=GNNShockResponseSchema)
async def simulate_gnn_shock(payload: GNNShockRequestSchema) -> GNNShockResponseSchema:
    worker_payload = await ml_client.try_worker(
        "/v1/gnn/shock",
        {
            "symbol": payload.symbol,
            "shock_percentage": payload.shock_percentage,
            "damping": payload.damping,
        },
    )
    if worker_payload is not None:
        return GNNShockResponseSchema(**worker_payload)

    if gnn_engine is None:
        raise HTTPException(status_code=503, detail="GNN Engine service unavailable")
    try:
        res = gnn_engine.simulate_shock(payload.symbol, payload.shock_percentage, payload.damping)
        return GNNShockResponseSchema(**res)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Shock simulation failed: {str(e)}")


def fetch_single_yfinance_quote(symbol: str, exchange: str = "NSE") -> LiveYfinanceQuoteSchema:
    clean_sym = symbol.replace("-EQ", "").strip().upper()
    yf_sym = resolve_yahoo_symbol(clean_sym, exchange)

    # 1. Fast authentic cache lookup from live_market_service
    cached = live_market_service._cache.get(clean_sym)
    if cached:
        return LiveYfinanceQuoteSchema(
            symbol=clean_sym,
            yf_symbol=yf_sym,
            company_name=cached.get("company_name", clean_sym),
            exchange=exchange.upper(),
            price=cached["price"],
            prev_close=cached["prev_close"],
            open_price=cached.get("open_price", cached["price"]),
            day_high=cached.get("day_high", cached["price"]),
            day_low=cached.get("day_low", cached["price"]),
            change_pts=cached.get("change_pts", round(cached["price"] - cached["prev_close"], 2)),
            change_pct=cached.get("change_24h", 0.0),
            volume=cached.get("volume_24h", 0),
            currency="INR",
            last_updated=datetime.now(timezone.utc).isoformat(),
            source="Yahoo Finance Live Direct"
        )
    
    price = 0.0
    prev_close = 0.0
    open_p = 0.0
    day_h = 0.0
    day_l = 0.0
    vol = 0
    y_high = 0.0
    y_low = 0.0
    mcap_cr = 0.0
    company_name = clean_sym
    pe_ratio = None
    
    try:
        t = yf.Ticker(yf_sym)
        fi = getattr(t, "fast_info", None)
        if fi:
            price = float(getattr(fi, "last_price", 0.0) or 0.0)
            prev_close = float(getattr(fi, "previous_close", 0.0) or 0.0)
            open_p = float(getattr(fi, "open", 0.0) or 0.0)
            day_h = float(getattr(fi, "day_high", 0.0) or 0.0)
            day_l = float(getattr(fi, "day_low", 0.0) or 0.0)
            vol = int(getattr(fi, "last_volume", 0) or 0)
            y_high = float(getattr(fi, "year_high", 0.0) or 0.0)
            y_low = float(getattr(fi, "year_low", 0.0) or 0.0)
            raw_mcap = getattr(fi, "market_cap", None)
            if raw_mcap:
                mcap_cr = round(float(raw_mcap) / 10000000.0, 2)
        
        # Fallback to history if fast_info missing price
        if price <= 0.0:
            hist = t.history(period="2d")
            if hist is not None and not hist.empty:
                latest = hist.iloc[-1]
                price = float(latest["Close"])
                vol = int(latest.get("Volume", 0))
                day_h = float(latest.get("High", price))
                day_l = float(latest.get("Low", price))
                open_p = float(latest.get("Open", price))
                if len(hist) > 1:
                    prev_close = float(hist.iloc[-2]["Close"])
                else:
                    prev_close = open_p
    except Exception as e:
        logger.warning(f"Error fetching live quote for {clean_sym} ({yf_sym}): {e}")

    data_source = "yfinance"
    is_simulated = False

    if price <= 0.0:
        from app.routers.websocket import manager
        live_tick = manager.live_state.get(clean_sym)
        if live_tick and float(live_tick.get("price", 0.0)) > 0.0:
            price = float(live_tick["price"])
            prev_close = float(live_tick.get("prev_close") or price)
            open_p = float(live_tick.get("open_price") or price)
            day_h = float(live_tick.get("day_high") or price)
            day_l = float(live_tick.get("day_low") or price)
            vol = int(live_tick.get("volume_24h") or 0)
            data_source = str(live_tick.get("data_source", "ws_live_state"))
            is_simulated = bool(live_tick.get("is_simulated", False))

    if price <= 0.0 and not settings.DATA_STRICT_MODE:
        # Non-strict fallback: read latest verified closing bar from local data_cache
        cache_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "ml_service", "data_cache"))
        for fname in (f"{clean_sym}-EQ.csv", f"{clean_sym}.csv"):
            fp = os.path.join(cache_dir, fname)
            if os.path.exists(fp):
                try:
                    import pandas as pd
                    cdf = pd.read_csv(fp).tail(2)
                    if not cdf.empty:
                        price = float(cdf.iloc[-1]["Close"])
                        prev_close = float(cdf.iloc[-2]["Close"]) if len(cdf) > 1 else price
                        open_p = float(cdf.iloc[-1].get("Open", price))
                        day_h = float(cdf.iloc[-1].get("High", price))
                        day_l = float(cdf.iloc[-1].get("Low", price))
                        vol = int(cdf.iloc[-1].get("Volume", 0))
                        data_source = "historical_csv_close"
                        is_simulated = True
                        break
                except Exception:
                    pass

    if price <= 0.0:
        raise HTTPException(
            status_code=503,
            detail=f"Authentic live quote unavailable for {clean_sym} ({yf_sym}).",
        )
    if prev_close <= 0.0:
        prev_close = price

    change_pts = round(price - prev_close, 2)
    change_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    return LiveYfinanceQuoteSchema(
        symbol=clean_sym,
        yf_symbol=yf_sym,
        company_name=company_name,
        exchange=exchange.upper(),
        price=round(price, 2),
        prev_close=round(prev_close, 2),
        open_price=round(open_p, 2) if open_p > 0 else round(price, 2),
        day_high=round(day_h, 2) if day_h > 0 else round(price, 2),
        day_low=round(day_l, 2) if day_l > 0 else round(price, 2),
        change_pts=change_pts,
        change_pct=change_pct,
        volume=vol,
        fifty_two_week_high=round(y_high, 2) if y_high > 0 else None,
        fifty_two_week_low=round(y_low, 2) if y_low > 0 else None,
        market_cap_cr=mcap_cr if mcap_cr > 0 else None,
        pe_ratio=pe_ratio,
        currency="INR",
        last_updated=datetime.now(timezone.utc).isoformat(),
        source=data_source,
        is_simulated=is_simulated,
        data_staleness_ms=0,
    )


def fetch_and_enrich_customer_portfolio(
    customer_id: str, 
    refresh_quotes: bool = True
) -> Tuple[PortfolioSummarySchema, Dict[str, LiveYfinanceQuoteSchema]]:
    """
    Retrieves customer's saved portfolio from custom database,
    fetches live real-time quotes concurrently from Yahoo Finance,
    and updates mark-to-market valuations and P&L.
    """
    raw_portfolio = customer_db.get_customer_portfolio(customer_id)
    raw_positions = raw_portfolio.get("positions", [])
    cash = float(raw_portfolio.get("cash_balance", 500000.0))

    if not raw_positions:
        empty_summary = PortfolioSummarySchema(
            total_equity=cash,
            realized_pnl=float(raw_portfolio.get("realized_pnl", 0.0)),
            unrealized_pnl=0.0,
            daily_pnl=0.0,
            daily_pnl_percentage=0.0,
            net_exposure=0.0,
            margin_usage=0.0,
            sharpe_ratio=float(raw_portfolio.get("sharpe_ratio", 0.0)),
            var_99=0.0,
            positions=[]
        )
        return empty_summary, {}

    symbols = list(set([p["symbol"] for p in raw_positions if p.get("symbol")]))
    quotes_map: Dict[str, LiveYfinanceQuoteSchema] = {}

    if refresh_quotes:
        max_workers = min(max(len(symbols), 1), 10)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {executor.submit(fetch_single_yfinance_quote, sym): sym for sym in symbols}
            for future in future_map:
                sym = future_map[future]
                try:
                    quotes_map[sym] = future.result()
                except Exception as e:
                    logger.error(f"Error fetching live quote for {sym}: {e}")

    updated_positions: List[PositionSchema] = []
    db_positions_data: List[Dict[str, Any]] = []
    total_invested = 0.0
    total_current = 0.0
    total_unrealized = 0.0
    total_day_pnl = 0.0
    gross_exposure = 0.0

    for p in raw_positions:
        sym = p["symbol"]
        qty = float(p.get("quantity", 0))
        entry_p = float(p.get("entry_price", 0))
        side = p.get("side", "LONG").upper()
        mult = 1.0 if side == "LONG" else -1.0
        lev = float(p.get("leverage", 1.0) or 1.0)

        quote = quotes_map.get(sym)
        if quote and quote.price > 0:
            cur_p = quote.price
            prev_close = quote.prev_close if (quote.prev_close and quote.prev_close > 0) else cur_p
        else:
            cur_p = float(p.get("current_price", entry_p) or entry_p)
            prev_close = cur_p

        unrealized = round((cur_p - entry_p) * qty * mult * lev, 2)
        day_pnl = round((cur_p - prev_close) * qty * mult * lev, 2)
        realized = float(p.get("realized_pnl", 0.0) or 0.0)

        pos_schema = PositionSchema(
            symbol=sym,
            quantity=qty,
            entry_price=entry_p,
            current_price=cur_p,
            unrealized_pnl=unrealized,
            realized_pnl=realized,
            side=side,
            leverage=lev
        )
        updated_positions.append(pos_schema)
        db_positions_data.append(pos_schema.model_dump())

        total_invested += (entry_p * qty)
        total_current += (cur_p * qty * mult * lev)
        gross_exposure += (cur_p * qty * lev)
        total_unrealized += unrealized
        total_day_pnl += day_pnl

    total_equity = round(cash + total_unrealized, 2)
    margin_usage = min(100.0, max(0.0, round((gross_exposure / max(1.0, total_equity * 4.0)) * 100.0, 2))) if total_equity > 0 else 0.0
    daily_pct = round((total_day_pnl / max(1.0, total_equity)) * 100.0, 2) if total_equity > 0 else 0.0

    # Persist live valuations back to custom database
    customer_db.update_live_metrics(
        customer_id=customer_id,
        updated_positions=db_positions_data,
        total_unrealized=total_unrealized,
        daily_pnl=total_day_pnl,
        net_exposure=total_current,
        gross_exposure=gross_exposure
    )

    cust_risk = compute_portfolio_var_cvar(db_positions_data, confidence=0.99, lookback_days=252)
    summary = PortfolioSummarySchema(
        total_equity=total_equity,
        realized_pnl=float(raw_portfolio.get("realized_pnl", 0.0)),
        unrealized_pnl=round(total_unrealized, 2),
        daily_pnl=round(total_day_pnl, 2),
        daily_pnl_percentage=daily_pct,
        net_exposure=round(total_current, 2),
        margin_usage=margin_usage,
        sharpe_ratio=float(raw_portfolio.get("sharpe_ratio", 0.0)),
        var_99=float(cust_risk["var_99"]),
        cvar_99=float(cust_risk["cvar_99"]),
        parametric_var_99=float(cust_risk["parametric_var_99"]),
        cornish_fisher_var_99=float(cust_risk["cornish_fisher_var_99"]),
        insufficient_history=bool(cust_risk["insufficient_history"]),
        positions=updated_positions
    )

    return summary, quotes_map


# =====================================================================
# CUSTOMER AUTHENTICATION & MANAGEMENT ENDPOINTS
# =====================================================================

@router.post("/customer/login", response_model=CustomerAuthResponseSchema)
async def login_customer(payload: CustomerLoginRequestSchema) -> CustomerAuthResponseSchema:
    """
    Authenticates a customer by email or customer_id.
    Immediately retrieves their saved portfolio and updates all positions
    with live market data from Yahoo Finance.
    """
    customer = customer_db.authenticate(payload.identifier, payload.password)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email/customer ID or password"
        )

    cid = customer["customer_id"]
    summary, quotes = fetch_and_enrich_customer_portfolio(cid, refresh_quotes=True)

    return CustomerAuthResponseSchema(
        status="SUCCESS",
        message=f"Welcome, {customer['name']}! Live Yahoo Finance portfolio synchronized.",
        auth_token=customer.get("auth_token"),
        customer=CustomerProfileSchema(**customer),
        portfolio=summary,
        live_quotes=quotes,
        live_synced=True,
        synced_at=datetime.now(timezone.utc).isoformat()
    )


@router.post("/customer/register", response_model=CustomerAuthResponseSchema)
async def register_customer(payload: CustomerRegisterRequestSchema) -> CustomerAuthResponseSchema:
    """
    Registers a new customer in our custom portfolio database engine.
    """
    success, msg, customer = customer_db.register_customer(
        name=payload.name,
        email=payload.email,
        password=payload.password,
        initial_cash=payload.initial_capital or 500000.0,
        tier=payload.account_tier or "PRO_QUANT"
    )

    if not success or not customer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg
        )

    summary, quotes = fetch_and_enrich_customer_portfolio(customer["customer_id"], refresh_quotes=False)

    return CustomerAuthResponseSchema(
        status="SUCCESS",
        message=f"Account created successfully for {customer['name']}.",
        auth_token=customer.get("auth_token"),
        customer=CustomerProfileSchema(**customer),
        portfolio=summary,
        live_quotes=quotes,
        live_synced=False,
        synced_at=datetime.now(timezone.utc).isoformat()
    )


@router.get("/customer/profiles", response_model=List[CustomerProfileSchema])
async def list_customer_profiles() -> List[CustomerProfileSchema]:
    """
    Returns list of public customer accounts in our custom database for fast switching.
    """
    profiles = customer_db.list_customer_profiles()
    return [CustomerProfileSchema(**p) for p in profiles]


@router.get("/customer/{customer_id}/live", response_model=CustomerLivePortfolioResponseSchema)
async def get_customer_live_portfolio(
    customer_id: str,
    refresh_live: bool = Query(default=True, description="Fetch live Yahoo Finance prices")
) -> CustomerLivePortfolioResponseSchema:
    """
    Retrieves customer's portfolio with live real-time quotes from Yahoo Finance.
    """
    customer = customer_db.get_customer(customer_id)
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    summary, quotes = fetch_and_enrich_customer_portfolio(customer_id, refresh_quotes=refresh_live)

    return CustomerLivePortfolioResponseSchema(
        customer=CustomerProfileSchema(**customer),
        summary=summary,
        live_quotes=quotes,
        synced_at=datetime.now(timezone.utc).isoformat(),
        source="yfinance"
    )


@router.post("/customer/{customer_id}/sync-positions", response_model=SyncPositionsResponseSchema)
async def sync_customer_positions(
    payload: SyncPositionsRequestSchema,
    customer_id: str = Depends(verify_customer_access)
) -> SyncPositionsResponseSchema:
    """
    Persists customer's portfolio positions into custom database
    and recalculates live valuations via Yahoo Finance.
    """
    pos_data = [p.model_dump() for p in payload.positions]
    customer_db.save_customer_positions(customer_id, pos_data)
    summary, _ = fetch_and_enrich_customer_portfolio(customer_id, refresh_quotes=True)

    return SyncPositionsResponseSchema(
        status="SUCCESS",
        message=f"Successfully synced {len(summary.positions)} positions to custom customer database",
        count=len(summary.positions),
        positions=summary.positions
    )


@router.delete("/customer/{customer_id}/positions/{symbol}")
async def delete_customer_position(
    symbol: str,
    customer_id: str = Depends(verify_customer_access)
):
    """Deletes a position for the specified customer."""
    customer_db.delete_position(customer_id, symbol)
    return {"status": "SUCCESS", "message": f"Deleted {symbol} from customer {customer_id}"}


@router.post("/customer/{customer_id}/clear")
async def clear_customer_portfolio(
    customer_id: str = Depends(verify_customer_access)
):
    """Clears all positions for the specified customer."""
    customer_db.clear_portfolio(customer_id)
    return {"status": "SUCCESS", "message": f"Portfolio cleared for customer {customer_id}"}


@router.post("/risk/recalculate-daily-gnn", response_model=GNNRiskPayloadSchema)
async def recalculate_daily_gnn_index() -> GNNRiskPayloadSchema:
    payload = await compute_and_cache_daily_gnn(force=True)
    return GNNRiskPayloadSchema(**payload)


# =====================================================================
# YAHOO FINANCE LIVE QUOTE STREAMING ENDPOINTS
# =====================================================================

@router.post("/yfinance-batch-quotes", response_model=BatchLiveQuotesResponseSchema)
async def get_yfinance_batch_quotes(payload: BatchLiveQuotesRequestSchema) -> BatchLiveQuotesResponseSchema:
    clean_symbols = [s.strip().upper() for s in payload.symbols if s and s.strip()]
    if not clean_symbols:
        return BatchLiveQuotesResponseSchema(
            timestamp=datetime.now(timezone.utc).isoformat(),
            source="yfinance",
            quotes={}
        )

    results: Dict[str, LiveYfinanceQuoteSchema] = {}
    max_workers = min(max(len(clean_symbols), 1), 10)
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(fetch_single_yfinance_quote, sym): sym
            for sym in clean_symbols
        }
        for future in future_map:
            sym = future_map[future]
            try:
                quote = future.result()
                results[sym] = quote
            except Exception as e:
                logger.error(f"Failed to fetch live quote for {sym}: {e}")

    return BatchLiveQuotesResponseSchema(
        timestamp=datetime.now(timezone.utc).isoformat(),
        source="yfinance",
        quotes=results
    )


@router.get("/yfinance-quote/{symbol}", response_model=LiveYfinanceQuoteSchema)
async def get_yfinance_single_quote(
    symbol: str, 
    exchange: Optional[str] = Query("NSE", description="Exchange: NSE or BSE")
) -> LiveYfinanceQuoteSchema:
    return fetch_single_yfinance_quote(symbol, exchange or "NSE")
