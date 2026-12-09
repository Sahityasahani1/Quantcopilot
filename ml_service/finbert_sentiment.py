"""
QuantCopilot AI - Upgraded Institutional Sentiment Engine (Phase 1: P1-02)

Replaces the legacy regex keyword counter with genuine ProsusAI/finbert INT8 ONNX inference
(via finbert_onnx.QuantizedFinBERTInference), batched RSS scoring, causal exponential
time-decay aggregation, and explicit synthetic-fallback tagging (`is_synthetic`).
"""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import logging
import math
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from ml_service.finbert_onnx import QuantizedFinBERTInference

logger = logging.getLogger("finbert_sentiment")

# Explicit fallback lexicon ONLY used when transformer weights are unreachable offline
FALLBACK_LEXICON: Dict[str, float] = {
    "surge": 0.72, "surges": 0.72, "beat": 0.70, "beats": 0.70, "profit": 0.62,
    "growth": 0.58, "upgrade": 0.75, "outperform": 0.72, "record": 0.60, "rally": 0.68,
    "dividend": 0.55, "buyback": 0.70, "expansion": 0.55, "bullish": 0.78, "strong": 0.52,
    "rises": 0.55, "gain": 0.50, "gains": 0.50, "breakout": 0.62, "order": 0.42,
    "plunge": -0.78, "plunges": -0.78, "loss": -0.68, "miss": -0.65, "misses": -0.65,
    "downgrade": -0.75, "penalty": -0.70, "fraud": -0.92, "default": -0.85, "drop": -0.58,
    "decline": -0.55, "bearish": -0.78, "weak": -0.52, "slump": -0.70, "crackdown": -0.72,
    "investigation": -0.68, "lawsuit": -0.65, "cuts": -0.48, "delay": -0.45, "warning": -0.62,
}

KEY_FINANCE_TERMS = [
    "earnings", "profit", "revenue", "margin", "guidance", "ebitda", "dividend",
    "buyback", "sebi", "rbi", "capex", "order", "upgrade", "downgrade", "nifty",
    "q1", "q2", "q3", "q4", "fii", "dii", "valuation", "debt", "breakout",
]


def _parse_dt(ts_str: Optional[str]) -> Optional[datetime]:
    if not ts_str:
        return None
    try:
        dt = parsedate_to_datetime(ts_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _extract_keywords(text: str, sentiment: str) -> List[str]:
    low = (text or "").lower()
    tokens = re.findall(r"[a-z0-9]+", low)
    found = [t.upper() if t in ("sebi", "rbi", "fii", "dii", "ebitda", "q1", "q2", "q3", "q4") else t.title() for t in KEY_FINANCE_TERMS if t in tokens]
    if not found:
        return [f"FinBERT {sentiment.title()}"]
    return found[:4]


class FinBERTSentimentAnalyzer:
    """Thread-safe Financial Sentiment Analyzer powered by INT8 ONNX ProsusAI/finbert."""

    def __init__(self, cache_ttl_secs: int = 900):
        self.cache_ttl_secs = int(cache_ttl_secs)
        self.onnx_engine = QuantizedFinBERTInference()
        self._cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def _analyze_lexicon_fallback(self, text: str) -> Dict[str, Any]:
        words = re.findall(r"[a-z]+", (text or "").lower())
        hits = [FALLBACK_LEXICON[w] for w in words if w in FALLBACK_LEXICON]
        raw = float(sum(hits) / max(1.0, math.sqrt(len(hits)))) if hits else 0.0
        score = max(-0.98, min(0.98, math.tanh(raw)))
        if score >= 0.12:
            label = "POSITIVE"
            conf = min(92.0, 58.0 + abs(score) * 35.0)
        elif score <= -0.12:
            label = "NEGATIVE"
            conf = min(92.0, 58.0 + abs(score) * 35.0)
        else:
            label = "NEUTRAL"
            conf = 68.0
        return {
            "sentiment": label,
            "sentiment_score": round(score, 4),
            "confidence_pct": round(conf, 2),
            "keywords": _extract_keywords(text, label),
            "engine_mode": "lexicon_fallback",
        }

    def analyze_batch(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Batch-scores texts via quantized ProsusAI/finbert ONNX with fallback protection."""
        if not texts:
            return []
        probs_list = self.onnx_engine.predict_probs_batch(texts)
        if probs_list is None or len(probs_list) != len(texts):
            return [self._analyze_lexicon_fallback(t) for t in texts]

        out: List[Dict[str, Any]] = []
        mode = self.onnx_engine.engine_mode
        for text, p in zip(texts, probs_list):
            p_pos = float(p.get("positive", 0.0))
            p_neg = float(p.get("negative", 0.0))
            p_neu = float(p.get("neutral", 0.0))
            polarity = p_pos - p_neg  # smooth [-1, 1] score

            if p_pos >= p_neg and p_pos >= p_neu and p_pos >= 0.42:
                label = "POSITIVE"
                conf = p_pos * 100.0
            elif p_neg >= p_pos and p_neg >= p_neu and p_neg >= 0.42:
                label = "NEGATIVE"
                conf = p_neg * 100.0
            else:
                label = "NEUTRAL"
                conf = max(p_neu, max(p_pos, p_neg)) * 100.0

            out.append({
                "sentiment": label,
                "sentiment_score": round(float(polarity), 4),
                "confidence_pct": round(float(conf), 2),
                "keywords": _extract_keywords(text, label),
                "probabilities": {"positive": round(p_pos, 4), "negative": round(p_neg, 4), "neutral": round(p_neu, 4)},
                "engine_mode": mode,
            })
        return out

    def analyze_text(self, text: str) -> Dict[str, Any]:
        """Scores a single financial headline or summary cleanly using FinBERT."""
        res = self.analyze_batch([text or ""])
        return res[0] if res else self._analyze_lexicon_fallback(text or "")

    def _fetch_rss_xml(self, url: str, timeout: float = 5.0) -> List[Dict[str, Any]]:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; QuantCopilot/2.0)"},
        )
        items: List[Dict[str, Any]] = []
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", (item.findtext("description") or "")).strip()
            source_el = item.find("source")
            publisher = source_el.text.strip() if source_el is not None and source_el.text else "Market RSS"
            if title:
                items.append({
                    "title": title,
                    "url": link or "https://www.nseindia.com",
                    "published_at": pub_date or datetime.now(timezone.utc).isoformat(),
                    "summary": (desc[:240] + "...") if len(desc) > 240 else (desc or title),
                    "publisher": publisher,
                })
        return items

    def _generate_fallback_news(self, symbol: str) -> List[Dict[str, Any]]:
        """Explicitly tagged offline fallback items (never disguised as live exchange news)."""
        clean_sym = symbol.replace("-EQ", "").strip().upper()
        now_iso = datetime.now(timezone.utc).isoformat()
        templates = [
            f"{clean_sym} institutional delivery turnover tracks 20-day NSE volume average",
            f"{clean_sym} quarterly earnings and margin outlook under analyst review",
            f"Sector rotation and domestic fund flows support balanced positioning in {clean_sym}",
            f"Derivatives open interest shifts cautiously ahead of monthly expiry for {clean_sym}",
        ]
        scored = self.analyze_batch(templates)
        out: List[Dict[str, Any]] = []
        for idx, (headline, sres) in enumerate(zip(templates, scored)):
            hid = hashlib.sha256(f"{clean_sym}:{idx}:{headline}".encode("utf-8")).hexdigest()[:12]
            out.append({
                "id": hid,
                "title": headline,
                "publisher": "Offline Fallback Feed (Simulated)",
                "published_at": now_iso,
                "url": f"https://www.nseindia.com/get-quotes/equity?symbol={urllib.parse.quote(clean_sym)}",
                "summary": "Offline placeholder shown because live RSS feeds were unreachable. Not a live market catalyst.",
                "sentiment": sres["sentiment"],
                "sentiment_score": sres["sentiment_score"],
                "confidence_pct": sres["confidence_pct"],
                "keywords": sres["keywords"],
                "is_synthetic": True,
                "engine_mode": sres.get("engine_mode", "lexicon_fallback"),
            })
        return out

    def fetch_ticker_news(self, symbol: str, limit: int = 8, force_refresh: bool = False) -> List[Dict[str, Any]]:
        clean_sym = symbol.replace("-EQ", "").replace(".NS", "").replace(".BO", "").strip().upper()
        now_ts = time.time()

        if not force_refresh:
            with self._lock:
                cached = self._cache.get(clean_sym)
                if cached and (now_ts - cached[0]) < self.cache_ttl_secs:
                    return cached[1][:limit]

        query = urllib.parse.quote(f"{clean_sym} stock NSE India")
        urls = [
            f"https://news.google.com/rss/search?q={query}&hl=en-IN&gl=IN&ceid=IN:en",
            f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(clean_sym)}.NS&region=IN&lang=en-IN",
        ]

        raw_items: List[Dict[str, Any]] = []
        seen_titles = set()
        for u in urls:
            try:
                for it in self._fetch_rss_xml(u, timeout=4.0):
                    t_norm = it["title"].lower().strip()
                    if t_norm not in seen_titles:
                        seen_titles.add(t_norm)
                        raw_items.append(it)
                    if len(raw_items) >= max(limit, 12):
                        break
            except Exception as exc:
                logger.debug(f"RSS fetch failed ({u}): {exc}")

        if not raw_items:
            fallback = self._generate_fallback_news(clean_sym)
            with self._lock:
                self._cache[clean_sym] = (now_ts, fallback)
            return fallback[:limit]

        # Batch-score every headline + summary in a single FinBERT pass
        texts_to_score = [f"{it['title']}. {it['summary']}" for it in raw_items]
        scored_list = self.analyze_batch(texts_to_score)

        enriched: List[Dict[str, Any]] = []
        for it, sc in zip(raw_items, scored_list):
            hid = hashlib.sha256(f"{clean_sym}:{it['title']}:{it['url']}".encode("utf-8")).hexdigest()[:12]
            enriched.append({
                "id": hid,
                "title": it["title"],
                "publisher": it["publisher"],
                "published_at": it["published_at"],
                "url": it["url"],
                "summary": it["summary"],
                "sentiment": sc["sentiment"],
                "sentiment_score": sc["sentiment_score"],
                "confidence_pct": sc["confidence_pct"],
                "keywords": sc["keywords"],
                "is_synthetic": False,
                "engine_mode": sc.get("engine_mode", "lexicon_fallback"),
            })

        with self._lock:
            self._cache[clean_sym] = (now_ts, enriched)
        return enriched[:limit]

    def compute_aggregate_sentiment(
        self,
        articles: List[Dict[str, Any]],
        as_of_ts: Optional[datetime] = None,
        half_life_hours: float = 48.0,
    ) -> Dict[str, Any]:
        """Aggregates scored articles using strictly causal exponential time-decay weighting."""
        if not articles:
            return {
                "overall_score": 0.0,
                "sentiment_label": "NEUTRAL",
                "confidence_pct": 0.0,
                "bullish_count": 0,
                "bearish_count": 0,
                "neutral_count": 0,
                "bullish_ratio": 0.0,
                "sentiment_trend": "STABLE",
            }

        ref_dt = as_of_ts.astimezone(timezone.utc) if as_of_ts is not None else datetime.now(timezone.utc)
        weighted_sum = 0.0
        weight_total = 0.0
        conf_sum = 0.0
        bull_cnt = 0
        bear_cnt = 0
        neut_cnt = 0
        valid_scores: List[float] = []

        for art in articles:
            art_dt = _parse_dt(art.get("published_at"))
            if as_of_ts is not None and art_dt is not None and art_dt > ref_dt:
                # Strict point-in-time guard: never allow future-stamped articles
                continue

            sc = float(art.get("sentiment_score", 0.0))
            cf = float(art.get("confidence_pct", 70.0))
            lbl = str(art.get("sentiment", "NEUTRAL")).upper()

            if art_dt is not None:
                age_hrs = max(0.0, (ref_dt - art_dt).total_seconds() / 3600.0)
                w = math.exp(-math.log(2.0) * age_hrs / max(1.0, half_life_hours))
            else:
                w = 1.0

            # Down-weight synthetic offline placeholders cleanly relative to genuine news
            if art.get("is_synthetic"):
                w *= 0.25

            weighted_sum += sc * w
            weight_total += w
            conf_sum += cf * w
            valid_scores.append(sc)

            if lbl == "POSITIVE" or sc > 0.12:
                bull_cnt += 1
            elif lbl == "NEGATIVE" or sc < -0.12:
                bear_cnt += 1
            else:
                neut_cnt += 1

        if weight_total <= 0.0:
            overall = 0.0
            avg_conf = 0.0
        else:
            overall = round(float(weighted_sum / weight_total), 4)
            avg_conf = round(float(conf_sum / weight_total), 2)

        if overall >= 0.12:
            label = "BULLISH"
        elif overall <= -0.12:
            label = "BEARISH"
        else:
            label = "NEUTRAL"

        tot = max(1, bull_cnt + bear_cnt + neut_cnt)
        bull_ratio = round((bull_cnt / tot) * 100.0, 2)

        if len(valid_scores) >= 2:
            half = len(valid_scores) // 2
            recent_avg = sum(valid_scores[:half]) / max(1, half)
            older_avg = sum(valid_scores[half:]) / max(1, len(valid_scores) - half)
            diff = recent_avg - older_avg
            trend = "IMPROVING" if diff > 0.08 else ("DETERIORATING" if diff < -0.08 else "STABLE")
        else:
            trend = "STABLE"

        return {
            "overall_score": overall,
            "sentiment_label": label,
            "confidence_pct": avg_conf,
            "bullish_count": bull_cnt,
            "bearish_count": bear_cnt,
            "neutral_count": neut_cnt,
            "bullish_ratio": bull_ratio,
            "sentiment_trend": trend,
        }

    def refresh_all_universe(self, tickers: List[str], limit: int = 8) -> int:
        refreshed = 0
        for sym in tickers:
            try:
                self.fetch_ticker_news(sym, limit=limit, force_refresh=True)
                refreshed += 1
            except Exception as exc:
                logger.debug(f"News refresh skipped for {sym}: {exc}")
        return refreshed

    def get_cache_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "cached_symbols": len(self._cache),
                "engine_mode": self.onnx_engine.engine_mode,
                "cache_ttl_secs": self.cache_ttl_secs,
            }


finbert_engine = FinBERTSentimentAnalyzer()
