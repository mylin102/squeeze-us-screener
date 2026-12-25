# Updated to include advanced ranking/RS fields, priority formatting, and keeping US option skew parameters
import csv
import json
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Dict, Any, Optional
from jinja2 import Environment, PackageLoader, FileSystemLoader

from squeeze.engine.ranker import is_priority_eligible, priority_sort_key


class ReportExporter:
    """
    Orchestrates the export of scan results into multiple formats (CSV, JSON, Markdown).
    """

    def __init__(self, templates_dir: Optional[Path] = None):
        if templates_dir is None:
            # Use PackageLoader for robust template discovery in installed packages
            self.jinja_env = Environment(
                loader=PackageLoader("squeeze.report", "templates"),
                autoescape=True
            )
        else:
            self.jinja_env = Environment(
                loader=FileSystemLoader(str(templates_dir)),
                autoescape=True
            )

    def _get_market_now(self) -> datetime:
        """Returns the current time in ET (New York) for US market."""
        return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=-5)))

    def _get_app_version(self) -> str:
        pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
        try:
            with open(pyproject_path, "rb") as f:
                return tomllib.load(f)["project"]["version"]
        except Exception:
            return "unknown"

    def export(self, results: List[Dict[str, Any]], output_base_dir: Path, extra_sections: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Dict[str, Path]:
        """
        Exports the results to CSV, JSON, and Markdown files in a date-stamped subdirectory.
        """
        now = self._get_market_now()
        date_str = now.strftime("%Y-%m-%d")
        export_dir = output_base_dir / date_str
        export_dir.mkdir(parents=True, exist_ok=True)
        
        timestamp = now.strftime("%H%M%S")
        
        # Define file paths
        csv_path = export_dir / f"scan_results_{timestamp}.csv"
        json_path = export_dir / f"scan_results_{timestamp}.json"
        md_path = export_dir / f"scan_summary_{timestamp}.md"
        
        # Execute exports — pass extra_sections so JSON includes ETF/regime data for the web dashboard
        self.to_csv(results, csv_path)
        self.to_json(results, json_path, extra_sections=extra_sections)
        self.to_markdown(results, md_path, extra_sections=extra_sections)
        
        return {
            "csv": csv_path,
            "json": json_path,
            "markdown": md_path
        }

    def to_csv(self, results: List[Dict[str, Any]], path: Path) -> None:
        """Saves results to a flat CSV file."""
        if not results:
            return

        headers = list(results[0].keys())
        
        with open(path, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(results)

    def to_json(self, results: List[Dict[str, Any]], path: Path,
                extra_sections: Optional[Dict[str, Any]] = None) -> None:
        """Saves results to JSON with metadata, ETF opportunities, and regime data.

        The web dashboard (docs/index.html) reads from docs/data/latest.json which
        is a copy of this file, so all extra sections must be present here.
        """
        extra_sections = extra_sections or {}
        now = self._get_market_now()
        data = {
            "metadata": {
                "timestamp":  now.isoformat(),
                "scan_date":  now.strftime("%Y-%m-%d %H:%M (ET)"),
                "count":      len(results),
                "app_version": self._get_app_version(),
            },
            # Stock results (main universe — ETFs excluded)
            "results": results,
            # ETF dual-role data — displayed in separate dashboard sections
            "regime_data":  extra_sections.get("regime_data", {}),
            "etf_results":  extra_sections.get("etf_results", []),
            "priority":     extra_sections.get("priority", []),
        }
        
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False, default=str)



    def to_markdown(self, results: List[Dict[str, Any]], path: Path, extra_sections: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> None:
        """Renders the Markdown summary using Jinja2."""
        # For backward compatibility, we split the results into buy/sell sections
        buy_signals = ["強烈買入 (爆發)", "買入 (動能增強)", "觀察 (跌勢收斂)"]
        sell_signals = ["強烈賣出 (跌破)", "賣出 (動能轉弱)"]

        buy_results = [r for r in results if r.get('Signal') in buy_signals]
        sell_results = [r for r in results if r.get('Signal') in sell_signals]

        content = self.render_summary(buy_results, sell_results, extra_sections=extra_sections)

        with open(path, 'w', encoding='utf-8') as f:
            f.write(content)

    def render_summary(self, 
                        buy_results: List[Dict[str, Any]] = None, 
                        sell_results: List[Dict[str, Any]] = None,
                        tracking_buys: Optional[List[Dict[str, Any]]] = None,
                        tracking_sells: Optional[List[Dict[str, Any]]] = None,
                        extra_sections: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> str:
        """Renders the summary content with Buy/Sell sections and tracking."""
        template = self.jinja_env.get_template("summary.md.j2")

        buy_results = buy_results or []
        sell_results = sell_results or []

        # Take Top 10 for display in report
        top_buys = sorted(buy_results, key=lambda x: x.get('momentum', 0), reverse=True)[:10]
        top_sells = sorted(sell_results, key=lambda x: x.get('momentum', 0), reverse=False)[:10]
        extra_sections = extra_sections or {}
        top_priority = self._top_priority(extra_sections.get("priority", []))
        top_houyi = sorted(extra_sections.get("houyi", []), key=lambda x: x.get('rally_pct', 0), reverse=True)[:10]
        top_whale = sorted(extra_sections.get("whale", []), key=lambda x: x.get('weekly_momentum', 0), reverse=True)[:10]
        render_data = {
            "date": self._get_market_now().strftime("%Y-%m-%d %H:%M:%S") + " (ET)",
            "app_version": self._get_app_version(),
            "buy_results": [self._format_result(r) for r in top_buys],
            "buy_count": len(buy_results),
            "sell_results": [self._format_result(r) for r in top_sells],
            "sell_count": len(sell_results),
            "tracking_buys": self._summarize_tracking_positions(tracking_buys or []),
            "tracking_sells": self._summarize_tracking_positions(tracking_sells or []),
            "priority_results": [self._format_result(r) for r in top_priority],
            "priority_count": len(top_priority),
            "houyi_results": [self._format_result(r) for r in top_houyi],
            "houyi_count": len(extra_sections.get("houyi", [])),
            "whale_results": [self._format_result(r) for r in top_whale],
            "whale_count": len(extra_sections.get("whale", [])),
            # ETF dual-role data — displayed in separate sections, not mixed with stocks
            "regime_data": extra_sections.get("regime_data", {}),
            "etf_results": [self._format_result(r) for r in extra_sections.get("etf_results", [])],
        }

        return template.render(**render_data)

    def render_html_summary(self, 
                            buy_results: List[Dict[str, Any]] = None, 
                            sell_results: List[Dict[str, Any]] = None,
                            tracking_buys: Optional[List[Dict[str, Any]]] = None,
                            tracking_sells: Optional[List[Dict[str, Any]]] = None,
                            extra_sections: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> str:
        """Renders the HTML summary content for high-quality emails."""
        template = self.jinja_env.get_template("summary.html.j2")

        buy_results = buy_results or []
        sell_results = sell_results or []

        # Take Top 10 for display
        top_buys = sorted(buy_results, key=lambda x: x.get('momentum', 0), reverse=True)[:10]
        top_sells = sorted(sell_results, key=lambda x: x.get('momentum', 0), reverse=False)[:10]
        
        extra_sections = extra_sections or {}
        top_priority = self._top_priority(extra_sections.get("priority", []))
        top_houyi = sorted(extra_sections.get("houyi", []), key=lambda x: x.get('rally_pct', 0), reverse=True)[:10]
        top_whale = sorted(extra_sections.get("whale", []), key=lambda x: x.get('weekly_momentum', 0), reverse=True)[:10]
        
        skew_data = extra_sections.get("skew", [])
        skew_results = sorted(
            [self._format_skew_result(r) for r in skew_data],
            key=lambda x: x.get("final_score_v2", 0), reverse=True,
        )
        
        render_data = {
            "date": self._get_market_now().strftime("%Y-%m-%d %H:%M:%S") + " (ET)",
            "app_version": self._get_app_version(),
            "buy_results": [self._format_result(r) for r in top_buys],
            "buy_count": len(buy_results),
            "sell_results": [self._format_result(r) for r in top_sells],
            "sell_count": len(sell_results),
            "tracking_buys": self._summarize_tracking_positions(tracking_buys or []),
            "tracking_sells": self._summarize_tracking_positions(tracking_sells or []),
            "priority_results": [self._format_result(r) for r in top_priority],
            "priority_count": len(top_priority),
            "houyi_results": [self._format_result(r) for r in top_houyi],
            "houyi_count": len(extra_sections.get("houyi", [])),
            "whale_results": [self._format_result(r) for r in top_whale],
            "whale_count": len(extra_sections.get("whale", [])),
            "skew_results": skew_results,
            "skew_count": len(skew_results),
            "skew_confirmed": [r for r in skew_results if r.get("score_delta", 0) > 0],
            "skew_downgraded": [r for r in skew_results if r.get("final_action") == "DOWNGRADED"],
            "skew_avoid": [r for r in skew_results if r.get("final_action") == "AVOID_OVERHEATED_IV"],
            # ETF dual-role data — displayed in separate sections, not mixed with stocks
            "regime_data": extra_sections.get("regime_data", {}),
            "etf_results": [self._format_result(r) for r in extra_sections.get("etf_results", [])],
        }

        return template.render(**render_data)

    def _summarize_tracking_positions(self, tracking_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in tracking_rows:
            ticker = row.get("ticker")
            if not ticker:
                continue
            grouped.setdefault(ticker, []).append(row)

        summaries = []
        for ticker, rows in grouped.items():
            ordered_rows = sorted(
                rows,
                key=lambda item: (item.get("date") or "", item.get("last_updated") or ""),
                reverse=True,
            )
            latest = dict(ordered_rows[0])
            entry_prices = [float(item["entry_price"]) for item in ordered_rows if item.get("entry_price") is not None]
            latest["entries"] = len(ordered_rows)
            latest["avg_entry_price"] = (sum(entry_prices) / len(entry_prices)) if entry_prices else latest.get("entry_price")
            latest["latest_entry_date"] = latest.get("date")
            latest["first_entry_date"] = ordered_rows[-1].get("date")
            # Days tracked spans the whole episode, not just the latest entry.
            latest["days_tracked"] = max(
                (int(item.get("days_tracked") or 0) for item in ordered_rows), default=0
            )
            # The displayed return must be the return on the displayed average
            # cost. Reusing the latest row's return_pct (computed from the
            # latest entry price only) made count>=2 rows arithmetically
            # inconsistent with their own avg_entry_price/current_price.
            avg_entry = latest["avg_entry_price"]
            current = latest.get("current_price")
            if avg_entry and current is not None and float(avg_entry) > 0:
                latest["return_pct"] = (float(current) / float(avg_entry) - 1.0) * 100.0
            stop_loss_messages = [str(item.get("stop_loss_message")) for item in ordered_rows if item.get("stop_loss_message")]
            latest["stop_loss_triggered"] = bool(stop_loss_messages)
            latest["stop_loss_message"] = stop_loss_messages[0] if stop_loss_messages else ""
            summaries.append(latest)

        # Cap displayed tickers only after grouping, so every shown ticker
        # keeps all of its entries (capping raw rows first silently reset
        # the average-cost baseline when older entries fell out).
        return sorted(
            summaries,
            key=lambda item: (item.get("latest_entry_date") or "", item.get("ticker") or ""),
            reverse=True,
        )[:25]

    @staticmethod
    def _top_priority(priority: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Buy Top 10: eligible buy signals only, skew vetoes removed,
        ranked by the skew-adjusted score when skew has run."""
        eligible = [r for r in priority if is_priority_eligible(r)]
        # Preserve the caller's ranking (it may be experimental-score based)
        # unless skew verdicts are present, which outrank the base score.
        if any(r.get("final_score_v2") is not None for r in eligible):
            eligible = sorted(eligible, key=priority_sort_key, reverse=True)
        return eligible[:10]

    def _format_result(self, r: Dict[str, Any]) -> Dict[str, Any]:
        """Ensures common keys exist for the template."""
        return {
            "ticker": r.get('ticker'),
            "name": r.get('name', 'Unknown'),
            "close": f"{r.get('Close', 0):.2f}",
            "momentum": r.get('momentum') or r.get('daily_momentum') or 0,
            "energy": r.get('energy_level', 0),
            "squeeze_active": r.get('is_squeezed') or r.get('is_houyi') or r.get('is_whale'),
            "signal": r.get('Signal', 'Neutral'),
            "has_houyi": r.get('has_houyi', False),
            "has_whale": r.get('has_whale', False),
            "composite_score": r.get('ranking_score', r.get('composite_score', 0)),
            "composite_score_v2": r.get("experimental_score", r.get("composite_score_v2", 0)),
            "rs_component_score": r.get("rs_component_score", 0),
            "score_version": r.get("ranking_score_version", r.get("score_version", "v1")),
            "rs_signal": r.get("rs_signal", ""),
            "final_score_v2": r.get("final_score_v2"),
            "score_delta": r.get("score_delta"),
            "final_action": r.get("final_action", ""),
            "rs_above_ema20": r.get("rs_above_ema20", False),
            "rs_new_high_60": r.get("rs_new_high_60", False),
        }

    def _format_skew_result(self, r: Dict[str, Any]) -> Dict[str, Any]:
        """Normalise a raw skew-enriched dict for template consumption."""
        return {
            "ticker": r.get("ticker", ""),
            "base_signal": r.get("base_signal", r.get("Signal", "")),
            "base_score": round(float(r.get("base_score", r.get("composite_score", 0)) or 0), 1),
            "score_delta": float(r.get("score_delta", 0) or 0),
            "final_score_v2": round(float(r.get("final_score_v2", 0) or 0), 1),
            "final_action": r.get("final_action", ""),
            "skew_bias": r.get("skew_bias", ""),
            "atm_iv": float(r.get("atm_iv", 0) or 0),
            "reason": r.get("reason", ""),
            "liquidity_ok": bool(r.get("liquidity_ok", False)),
        }
