"""
services/telegram_service.py — Telegram bot (human-in-the-loop gate)

Commands:
  /start           — Welcome + command list
  /research TICKER — Trigger brain.research() → send proposal with approve button
  /status          — Shield drawdown %, last poll, market open/closed
  /portfolio       — T212 positions with live P&L
  /orders          — Show all resting (pending) orders in the local DB
  /cancel TICKER   — Cancel all open orders for ticker
  /pnl             — P&L summary toward 50% annual target

Inline buttons on proposals:
  [✅ Approve]   — Execute 3 entry tranches + place exit limit orders
  [📄 Full Thesis] — Send full thesis markdown (may be long)
  [❌ Cancel]     — Dismiss proposal

Security: ALL handlers verify update.effective_chat.id == ALLOWED_CHAT_ID.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

import aiosqlite
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from aegis.brain import AegisBrain, PriceContext, ResearchResult, SwapSuggestion
from aegis.execution import OrderPlan, TrancheExecutor, build_order_plan
from aegis.shield import AegisShield
from aegis.t212_client import T212Client
from aegis.var_gate import VaRResult, check_var
from aegis import database as db

if TYPE_CHECKING:
    pass

log = logging.getLogger("aegis.telegram")

# ── Env config ────────────────────────────────────────────────────────────────
_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
_ALLOWED_CHAT_ID = int(os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "0"))


def _authorised(update: Update) -> bool:
    """Silently drop messages from unauthorised chat IDs."""
    chat_id = update.effective_chat.id if update.effective_chat else 0
    if chat_id != _ALLOWED_CHAT_ID:
        log.warning("Unauthorised chat_id=%s — dropping message", chat_id)
        return False
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Telegram proposal builder
# ─────────────────────────────────────────────────────────────────────────────

_MAX_MSG_LEN = 4096  # Telegram message limit


def _build_proposal_text(
    result: ResearchResult,
    plan: OrderPlan | None,
    var_result: VaRResult | None = None,
) -> str:
    """Build the short proposal card sent to Telegram."""
    pc = result.price_ctx
    signal_emoji = {
        "BUY": "🟢", "OVERWEIGHT": "🟡", "HOLD": "⚪",
        "UNDERWEIGHT": "🟠", "SELL": "🔴",
    }.get(result.signal, "❓")

    header = (
        f"{signal_emoji} *{result.ticker}* — *{result.signal}*  "
        f"(Bull: {result.bull_score}/10 | Bear: {result.bear_score}/10)\n"
    )

    if pc:
        eta_str = (
            f"~{pc.exit_t1_eta_weeks} weeks"
            if pc.exit_t1_eta_weeks < 78
            else "12+ months"
        )
        price_section = (
            f"\n📈 *PRICE CONTEXT*\n"
            f"{_esc(pc.price_narrative)}\n\n"
            f"🎯 *RECOVERY STAGE:* {pc.stage}\n"
            f"{_esc(pc.stage_detail)}\n"
        )
        entry_section = (
            f"\n💰 *ENTRY PLAN*\n"
            f"  T1: ${pc.entry_t1:.2f}  market order now  (33%)\n"
            f"  T2: ${pc.entry_t2:.2f}  limit at support  (33%)\n"
            f"  T3: ${pc.entry_t3:.2f}  limit breakout  (34%)\n"
        )
        exit_section = (
            f"\n🏁 *EXIT TARGETS*\n"
            f"  First sell: ${pc.exit_t1_price:.2f}  (+{pc.exit_t1_pct:.0%})  ETA: {eta_str}\n"
            f"  Runner:     ${pc.exit_t2_price:.2f}  (+{pc.exit_t2_pct:.0%})\n"
        )
    else:
        price_section = "\n⚠️ Price data unavailable — verify manually.\n"
        entry_section = ""
        exit_section = ""

    if plan:
        capital_section = (
            f"\n💵 *ALLOCATION:* ${plan.capital:,.0f}\n"
            f"  T1: {plan.t1_qty:.4f} shares  |  "
            f"T2: {plan.t2_qty:.4f}  |  T3: {plan.t3_qty:.4f}\n"
        )
    else:
        capital_section = ""

    # VaR risk section
    if var_result:
        if var_result.breach:
            var_section = (
                f"\n🚫 *VaR BREACH — APPROVAL BLOCKED*\n"
                f"  Current portfolio VaR: {var_result.portfolio_var_pct:.2%}\n"
                f"  With {result.ticker}: *{var_result.proposed_var_pct:.2%}*\n"
                f"  Limit: {var_result.threshold_pct:.2%}\n"
                f"  Reduce size or wait for risk to decrease.\n"
            )
        else:
            var_section = (
                f"\n📊 *RISK CHECK*\n"
                f"  Portfolio VaR: {var_result.portfolio_var_pct:.2%}"
                f" → {var_result.proposed_var_pct:.2%}"
                f" (limit: {var_result.threshold_pct:.2%}) ✅\n"
            )
    else:
        var_section = ""

    # ── Swap suggestion section (Phase 9) ─────────────────────────────
    swap = getattr(result, "swap_suggestion", None)
    if swap:
        swap_section = (
            f"\n🔄 *SWAP SUGGESTION*\n"
            f"  Sell: {swap.sell_ticker}  {swap.sell_qty:.2f} shares "
            f"@ ${swap.sell_current_price:.2f}"
            f"  (avg ${swap.sell_avg_price:.2f}, P&L: +{swap.sell_pnl_pct:.1%})\n"
            f"  Proceeds: ~${swap.sell_proceeds:,.2f}\n"
            f"  Buy: {swap.buy_ticker}  ${swap.buy_capital:,.0f} allocated\n"
            f"  💡 {_esc(swap.reason)}\n"
        )
    else:
        swap_section = ""

    text = header + price_section + entry_section + exit_section + capital_section + var_section + swap_section

    # Safety: truncate if too long for Telegram
    if len(text) > _MAX_MSG_LEN - 50:
        text = text[: _MAX_MSG_LEN - 100] + "\n\n_(truncated)_"

    return text


def _esc(text: str) -> str:
    """Minimal Markdown-safe escaping for Telegram."""
    # Only escape characters that break Markdown V1 parsing
    return text.replace("_", "\\_").replace("*", "\\*").replace("`", "\\`")


# ─────────────────────────────────────────────────────────────────────────────
# Bot class
# ─────────────────────────────────────────────────────────────────────────────

class AegisTelegramBot:
    """Human-in-the-loop Telegram gate for Aegis Trader."""

    def __init__(
        self,
        brain: AegisBrain,
        executor: TrancheExecutor,
        shield: AegisShield,
        t212: T212Client,
        conn: aiosqlite.Connection,
        position_size_pct: float = 0.10,
        position_size_max: float = 5000.0,
        shield_cfg: dict | None = None,
    ) -> None:
        self._brain = brain
        self._executor = executor
        self._shield = shield
        self._t212 = t212
        self._conn = conn
        self._position_size_pct = position_size_pct
        self._position_size_max = position_size_max

        # VaR gate config
        scfg = shield_cfg or {}
        self._var_threshold = scfg.get("max_1day_var_pct", 0.03)
        self._var_confidence = scfg.get("var_confidence", 0.95)
        self._var_lookback = scfg.get("var_lookback_days", 252)

        # Cache last proposal per ticker for approve/cancel buttons
        self._pending: dict[str, tuple[ResearchResult, OrderPlan | None, VaRResult | None]] = {}

        self._app: Application | None = None

    # ── Build the Application ─────────────────────────────────────────────

    def build(self) -> Application:
        """Build and return the Telegram Application (call once)."""
        self._app = (
            Application.builder()
            .token(_BOT_TOKEN)
            .build()
        )

        self._app.add_handler(CommandHandler("start", self._cmd_start))
        self._app.add_handler(CommandHandler("research", self._cmd_research))
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(CommandHandler("portfolio", self._cmd_portfolio))
        self._app.add_handler(CommandHandler("orders", self._cmd_orders))
        self._app.add_handler(CommandHandler("cancel", self._cmd_cancel))
        self._app.add_handler(CommandHandler("pnl", self._cmd_pnl))
        self._app.add_handler(CallbackQueryHandler(self._callback_handler))

        return self._app

    # ── Command handlers ──────────────────────────────────────────────────

    async def _cmd_start(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return
        await update.message.reply_text(
            "🛡️ *Aegis Trader* — Position Trading Engine\n\n"
            "Commands:\n"
            "/research TICKER — Run AI research + get proposal\n"
            "/status — Shield status & drawdown\n"
            "/portfolio — Open positions & P&L\n"
            "/orders — Resting limit orders (T2/T3 pending fills)\n"
            "/pnl — Return summary toward 50% target\n"
            "/cancel TICKER — Cancel all pending orders\n",
            parse_mode=ParseMode.MARKDOWN,
        )

    async def _cmd_research(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return

        args = ctx.args or []
        if not args:
            await update.message.reply_text("Usage: /research TICKER")
            return

        ticker = args[0].upper()
        await update.message.reply_text(
            f"🔬 Researching *{ticker}*… this takes 3–10 minutes.",
            parse_mode=ParseMode.MARKDOWN,
        )

        # ── Phase 8: Fetch portfolio data for brain context ─────────
        research_positions = None
        research_nlv = None
        try:
            research_positions = await self._t212.get_positions()
            summary = await self._t212.get_account_summary()
            research_nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
        except Exception:
            log.warning("Failed to fetch portfolio for brain context — running without")

        pending_capital: dict[str, float] = {}
        try:
            pending_capital = await db.get_committed_capital_by_ticker(self._conn)
        except Exception:
            log.warning("Failed to fetch pending capital — treating as zero")

        result = await self._brain.research(
            ticker, self._conn,
            positions=research_positions, nlv=research_nlv,
            pending_capital=pending_capital,
        )

        # ── Compute position capital from live NLV ────────────────────
        capital = self._position_size_max  # fallback if T212 call fails
        positions = []
        nlv = 0.0
        try:
            positions = await self._t212.get_positions()
            summary = await self._t212.get_account_summary()
            nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
            if nlv > 0:
                capital = min(
                    nlv * self._position_size_pct,
                    self._position_size_max,
                )
                log.info(
                    "Position sizing: %.0f%% of NLV €%.2f = €%.2f (cap €%.2f)",
                    self._position_size_pct * 100, nlv, capital,
                    self._position_size_max,
                )
        except Exception:
            log.exception("Failed to fetch NLV for position sizing — using cap €%.2f",
                          self._position_size_max)

        # Build order plan if price context available
        plan: OrderPlan | None = None
        if result.price_ctx and result.signal in ("BUY", "OVERWEIGHT"):
            plan = build_order_plan(ticker, capital, result.price_ctx)

        # ── Pre-proposal VaR check ────────────────────────────────────
        var_result: VaRResult | None = None
        if plan:
            try:
                if not positions:  # may already be fetched above
                    positions = await self._t212.get_positions()
                if nlv == 0:
                    summary = await self._t212.get_account_summary()
                    nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
                var_result = await check_var(
                    positions=positions,
                    nlv=nlv,
                    proposed_ticker=ticker,
                    proposed_value=plan.capital,
                    confidence=self._var_confidence,
                    lookback_days=self._var_lookback,
                    threshold_pct=self._var_threshold,
                )
                if var_result.breach:
                    log.warning(
                        "VaR BREACH at proposal for %s: %.2f%% > %.2f%%",
                        ticker, var_result.proposed_var_pct * 100,
                        var_result.threshold_pct * 100,
                    )
            except Exception:
                log.exception("VaR check failed during /research %s", ticker)

        self._pending[ticker] = (result, plan, var_result)

        text = _build_proposal_text(result, plan, var_result)

        # Build inline keyboard — hide Approve if VaR breach
        buttons = []
        var_breach = var_result.breach if var_result else False
        if result.signal in ("BUY", "OVERWEIGHT") and plan and not var_breach:
            swap = getattr(result, "swap_suggestion", None)
            if swap:
                buttons.append(
                    InlineKeyboardButton("✅ Approve Swap", callback_data=f"approve_swap:{ticker}")
                )
                buttons.append(
                    InlineKeyboardButton("✅ Buy Only", callback_data=f"buy_only:{ticker}")
                )
            else:
                buttons.append(
                    InlineKeyboardButton("✅ Approve", callback_data=f"approve:{ticker}")
                )
        buttons.append(
            InlineKeyboardButton("📄 Full Thesis", callback_data=f"thesis:{ticker}")
        )
        buttons.append(
            InlineKeyboardButton("❌ Dismiss", callback_data=f"dismiss:{ticker}")
        )
        keyboard = InlineKeyboardMarkup([buttons])

        await update.message.reply_text(
            text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard,
        )

    async def _cmd_status(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return

        market = "🟢 OPEN" if self._shield.is_market_open() else "🔴 CLOSED"
        nlv = self._shield.last_net_liquidation
        dd = self._shield.last_drawdown_pct

        nlv_str = f"${nlv:,.2f}" if nlv is not None else "Polling…"
        dd_str = f"{dd:.1%}" if dd > 0 else "0%"
        triggered = " 🚨 CIRCUIT BREAKER ACTIVE" if self._shield._triggered else ""

        await update.message.reply_text(
            f"🛡️ *Shield Status*\n"
            f"Market: {market}\n"
            f"Net Liquidation: {nlv_str}\n"
            f"Today's Drawdown: {dd_str}{triggered}\n",
            parse_mode=ParseMode.MARKDOWN,
        )

    async def _cmd_portfolio(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return

        positions = await self._t212.get_positions()
        if not positions:
            await update.message.reply_text("📭 No open positions.")
            return

        lines = ["📊 *Open Positions*\n"]
        for pos in positions:
            ticker = pos.get("ticker", "?")
            qty = pos.get("quantity", 0)
            avg = pos.get("averagePrice", 0)
            ppl = pos.get("ppl", 0)
            ppl_pct = pos.get("pplPct", 0)
            emoji = "🟢" if ppl >= 0 else "🔴"
            lines.append(
                f"{emoji} *{ticker}*  qty={qty:.2f}  avg=${avg:.2f}  "
                f"P&L: ${ppl:.2f} ({ppl_pct:.1%})"
            )

        text = "\n".join(lines)
        if len(text) > _MAX_MSG_LEN:
            text = text[: _MAX_MSG_LEN - 50] + "\n_(truncated)_"
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

    async def _cmd_orders(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        """Show all pending (resting) orders tracked in the local DB."""
        if not _authorised(update):
            return

        rows = await db.get_pending_orders_summary(self._conn)
        if not rows:
            await update.message.reply_text(
                "✅ No pending resting orders in the database."
            )
            return

        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        lines = ["📋 *Resting Orders (pending fills)*\n"]
        current_ticker = None
        for r in rows:
            if r["ticker"] != current_ticker:
                current_ticker = r["ticker"]
                lines.append(f"\n*{current_ticker}*")

            direction = r.get("direction", "?").upper()
            tranche = r.get("tranche", "?")
            qty = r.get("quantity") or 0
            price = r.get("price")
            order_id = r.get("order_id") or "—"
            approved_at_str = r.get("approved_at") or ""
            age = ""
            if approved_at_str:
                try:
                    ts = datetime.fromisoformat(approved_at_str.replace("Z", "+00:00"))
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    delta = now - ts
                    hours = int(delta.total_seconds() // 3600)
                    mins = int((delta.total_seconds() % 3600) // 60)
                    age = f"  _{hours}h {mins}m ago_"
                except Exception:
                    pass

            price_str = f"€{price:.4f}" if price else "market"
            lines.append(
                f"  T{tranche} {direction} {qty:.4f} @ {price_str} | id={order_id}{age}"
            )

        text = "\n".join(lines)
        if len(text) > _MAX_MSG_LEN:
            text = text[: _MAX_MSG_LEN - 50] + "\n_(truncated)_"
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

    async def _cmd_cancel(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return

        args = ctx.args or []
        if not args:
            await update.message.reply_text("Usage: /cancel TICKER")
            return

        ticker = args[0].upper()
        count = await self._executor.cancel_ticker_orders(ticker, self._conn)
        await update.message.reply_text(
            f"Cancelled {count} pending order(s) for *{ticker}*.",
            parse_mode=ParseMode.MARKDOWN,
        )

    async def _cmd_pnl(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        if not _authorised(update):
            return

        summary = await self._t212.get_account_summary()
        total_value = float(summary.get("totalValue", 0) or summary.get("cash", 0))

        pnl = await db.get_pnl_summary(self._conn, starting_capital=total_value)

        await update.message.reply_text(
            f"📈 *P&L Summary (50% target)*\n\n"
            f"Capital Gains: ${pnl['realised_gain']:+,.2f}\n"
            f"Dividend Income: ${pnl['dividend_income']:+,.2f}\n"
            f"Total Return: ${pnl['total_return']:+,.2f} ({pnl['total_return_pct']:+.1%})\n"
            f"Target: {pnl['target_pct']:.0f}%  |  Remaining: {pnl['remaining_pct']:.1f}%\n",
            parse_mode=ParseMode.MARKDOWN,
        )

    # ── Callback (inline button) handler ──────────────────────────────────

    async def _callback_handler(
        self, update: Update, ctx: ContextTypes.DEFAULT_TYPE,
    ) -> None:
        query = update.callback_query
        if not query:
            return
        await query.answer()

        chat_id = query.message.chat_id if query.message else 0
        if chat_id != _ALLOWED_CHAT_ID:
            return

        data = query.data or ""
        if ":" not in data:
            return

        action, ticker = data.split(":", 1)

        if action == "approve":
            await self._handle_approve(query, ticker)
        elif action == "approve_swap":
            await self._handle_approve_swap(query, ticker)
        elif action == "buy_only":
            await self._handle_approve(query, ticker)
        elif action == "thesis":
            await self._handle_thesis(query, ticker)
        elif action == "dismiss":
            await self._handle_dismiss(query, ticker)

    async def _handle_approve(self, query, ticker: str) -> None:
        """Execute entry tranches + place exit orders (with VaR re-check)."""
        pending = self._pending.get(ticker)
        if not pending:
            await query.edit_message_text(f"❌ No pending proposal for {ticker}.")
            return

        result, plan, cached_var = pending
        if plan is None:
            await query.edit_message_text(
                f"❌ Cannot approve {ticker} — no order plan (signal was {result.signal})."
            )
            return

        if not self._shield.is_market_open():
            await query.edit_message_text(
                f"⏰ Market is closed. Cannot execute orders for {ticker} now.\n"
                f"Run /research {ticker} again when the market is open."
            )
            return

        # ── VaR re-check (portfolio may have changed since /research) ──
        await query.edit_message_text(
            f"📊 Re-checking VaR for *{ticker}*…",
            parse_mode=ParseMode.MARKDOWN,
        )

        var_info = "VaR: N/A"
        try:
            positions = await self._t212.get_positions()
            summary = await self._t212.get_account_summary()
            nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))

            var_result = await check_var(
                positions=positions,
                nlv=nlv,
                proposed_ticker=ticker,
                proposed_value=plan.capital,
                confidence=self._var_confidence,
                lookback_days=self._var_lookback,
                threshold_pct=self._var_threshold,
            )

            if var_result.breach:
                log.warning(
                    "VaR BREACH at approve for %s: proposed=%.2f%% > threshold=%.2f%%",
                    ticker, var_result.proposed_var_pct * 100,
                    var_result.threshold_pct * 100,
                )
                await query.edit_message_text(
                    f"⚠️ *VaR BREACH — Trade blocked*\n\n"
                    f"Portfolio risk changed since proposal.\n"
                    f"Adding *{ticker}* (${plan.capital:,.0f}) would push "
                    f"1-day VaR to *{var_result.proposed_var_pct:.2%}* "
                    f"(limit: {var_result.threshold_pct:.2%}).\n\n"
                    f"Run /research {ticker} to get updated proposal.",
                    parse_mode=ParseMode.MARKDOWN,
                )
                return

            var_info = (
                f"VaR OK: {var_result.proposed_var_pct:.2%} "
                f"(limit {var_result.threshold_pct:.2%})"
            )
            log.info("VaR re-check passed for %s: %s", ticker, var_info)

        except Exception:
            log.exception("VaR re-check failed for %s — proceeding anyway", ticker)
            var_info = "VaR re-check failed (proceeding)"

        # ── Execute orders ────────────────────────────────────────────
        await query.edit_message_text(
            f"⏳ Executing 3 entry tranches for *{ticker}*… ({var_info})",
            parse_mode=ParseMode.MARKDOWN,
        )

        try:
            entry_ids = await self._executor.execute_entry(plan, self._conn)
            # Only T1 (market order) is guaranteed filled at this point.
            # T2/T3 are resting limit orders — exit sells cover T1 only.
            exit_ids = await self._executor.place_exit_orders(
                plan, plan.t1_qty, self._conn,
            )

            del self._pending[ticker]

            await query.message.reply_text(
                f"✅ *{ticker}* — Orders placed!\n\n"
                f"Entry: 3 tranches (DB IDs: {entry_ids})\n"
                f"Exit: 2 limit sells (DB IDs: {exit_ids})\n"
                f"📊 {var_info}\n\n"
                f"Check Trading 212 app to confirm fills.",
                parse_mode=ParseMode.MARKDOWN,
            )

        except Exception as exc:
            log.exception("Failed to execute orders for %s", ticker)
            await query.message.reply_text(
                f"🚨 Order execution failed for *{ticker}*:\n`{exc}`",
                parse_mode=ParseMode.MARKDOWN,
            )

    async def _handle_approve_swap(self, query, ticker: str) -> None:
        """Execute swap: sell existing position, then buy new one."""
        pending = self._pending.get(ticker)
        if not pending:
            await query.edit_message_text(f"❌ No pending proposal for {ticker}.")
            return

        result, plan, cached_var = pending
        swap = getattr(result, "swap_suggestion", None)

        if not swap or not plan:
            await query.edit_message_text(
                f"❌ No swap suggestion available for {ticker}."
            )
            return

        if not self._shield.is_market_open():
            await query.edit_message_text(
                f"⏰ Market is closed. Cannot execute swap for {ticker} now.\n"
                f"Run /research {ticker} again when the market is open."
            )
            return

        # ── VaR re-check ──────────────────────────────────────────────
        await query.edit_message_text(
            f"📊 Re-checking VaR for *{ticker}* swap…",
            parse_mode=ParseMode.MARKDOWN,
        )

        var_info = "VaR: N/A"
        try:
            positions = await self._t212.get_positions()
            summary = await self._t212.get_account_summary()
            nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))

            var_result = await check_var(
                positions=positions,
                nlv=nlv,
                proposed_ticker=ticker,
                proposed_value=plan.capital,
                confidence=self._var_confidence,
                lookback_days=self._var_lookback,
                threshold_pct=self._var_threshold,
            )

            if var_result.breach:
                log.warning(
                    "VaR BREACH at swap approve for %s: proposed=%.2f%% > threshold=%.2f%%",
                    ticker, var_result.proposed_var_pct * 100,
                    var_result.threshold_pct * 100,
                )
                await query.edit_message_text(
                    f"⚠️ *VaR BREACH — Swap blocked*\n\n"
                    f"Adding *{ticker}* (${plan.capital:,.0f}) would push "
                    f"1-day VaR to *{var_result.proposed_var_pct:.2%}* "
                    f"(limit: {var_result.threshold_pct:.2%}).\n\n"
                    f"Run /research {ticker} to get updated proposal.",
                    parse_mode=ParseMode.MARKDOWN,
                )
                return

            var_info = (
                f"VaR OK: {var_result.proposed_var_pct:.2%} "
                f"(limit {var_result.threshold_pct:.2%})"
            )
        except Exception:
            log.exception("VaR re-check failed for swap %s — proceeding anyway", ticker)
            var_info = "VaR re-check failed (proceeding)"

        # ── Execute swap ──────────────────────────────────────────────
        await query.edit_message_text(
            f"⏳ Executing swap: sell *{swap.sell_ticker}* → buy *{ticker}*… ({var_info})",
            parse_mode=ParseMode.MARKDOWN,
        )

        try:
            result_dict = await self._executor.execute_swap(swap, plan, self._conn)
            del self._pending[ticker]

            await query.message.reply_text(
                f"✅ *SWAP COMPLETE*\n\n"
                f"Sold: {swap.sell_ticker} × {swap.sell_qty:.2f} shares "
                f"(+{swap.sell_pnl_pct:.1%} profit locked)\n"
                f"Bought: {ticker} — 3 entry tranches placed\n"
                f"Exit: 2 limit sells placed\n"
                f"📊 {var_info}\n\n"
                f"Check Trading 212 app to confirm fills.",
                parse_mode=ParseMode.MARKDOWN,
            )

        except Exception as exc:
            log.exception("Swap execution failed: %s → %s", swap.sell_ticker, ticker)
            await query.message.reply_text(
                f"🚨 Swap execution failed for *{ticker}*:\n`{exc}`",
                parse_mode=ParseMode.MARKDOWN,
            )

    async def _handle_thesis(self, query, ticker: str) -> None:
        """Send the full thesis markdown."""
        pending = self._pending.get(ticker)
        if not pending:
            await query.message.reply_text(f"No thesis available for {ticker}.")
            return

        result, _ , _= pending
        thesis = result.thesis_md

        # Split into chunks if needed (Telegram 4096 char limit)
        chunks = [thesis[i: i + _MAX_MSG_LEN] for i in range(0, len(thesis), _MAX_MSG_LEN)]
        for chunk in chunks:
            await query.message.reply_text(chunk)

    async def _handle_dismiss(self, query, ticker: str) -> None:
        """Dismiss the proposal."""
        self._pending.pop(ticker, None)
        await query.edit_message_text(f"✖️ Proposal for {ticker} dismissed.")

    # ── Public helpers for other modules ──────────────────────────────────

    async def send_alert(self, message: str, urgent: bool = False) -> None:
        """Send an alert message to the allowed chat. Used by Shield."""
        if not self._app or not self._app.bot:
            log.warning("Cannot send alert — bot not initialised")
            return
        prefix = "🚨 " if urgent else "ℹ️ "
        try:
            msg = await self._app.bot.send_message(
                chat_id=_ALLOWED_CHAT_ID,
                text=prefix + message,
                parse_mode=ParseMode.MARKDOWN,
            )
            if urgent and msg:
                await self._app.bot.pin_chat_message(
                    chat_id=_ALLOWED_CHAT_ID, message_id=msg.message_id,
                )
        except Exception:
            log.exception("Failed to send Telegram alert")

    async def send_proposal(
        self, result: ResearchResult, plan: OrderPlan | None = None,
    ) -> None:
        """Send a proposal card programmatically (e.g. from screener pipeline)."""
        if not self._app or not self._app.bot:
            log.warning("Cannot send proposal — bot not initialised")
            return

        # Run VaR check for programmatic proposals too
        var_result: VaRResult | None = None
        if plan:
            try:
                positions = await self._t212.get_positions()
                summary = await self._t212.get_account_summary()
                nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
                var_result = await check_var(
                    positions=positions,
                    nlv=nlv,
                    proposed_ticker=result.ticker,
                    proposed_value=plan.capital,
                    confidence=self._var_confidence,
                    lookback_days=self._var_lookback,
                    threshold_pct=self._var_threshold,
                )
            except Exception:
                log.exception("VaR check failed for send_proposal %s", result.ticker)

        self._pending[result.ticker] = (result, plan, var_result)
        text = _build_proposal_text(result, plan, var_result)

        buttons = []
        var_breach = var_result.breach if var_result else False
        if result.signal in ("BUY", "OVERWEIGHT") and plan and not var_breach:
            swap = getattr(result, "swap_suggestion", None)
            if swap:
                buttons.append(
                    InlineKeyboardButton(
                        "✅ Approve Swap", callback_data=f"approve_swap:{result.ticker}",
                    )
                )
                buttons.append(
                    InlineKeyboardButton(
                        "✅ Buy Only", callback_data=f"buy_only:{result.ticker}",
                    )
                )
            else:
                buttons.append(
                    InlineKeyboardButton(
                        "✅ Approve", callback_data=f"approve:{result.ticker}",
                    )
                )
        buttons.append(
            InlineKeyboardButton(
                "📄 Full Thesis", callback_data=f"thesis:{result.ticker}",
            )
        )
        buttons.append(
            InlineKeyboardButton(
                "❌ Dismiss", callback_data=f"dismiss:{result.ticker}",
            )
        )
        keyboard = InlineKeyboardMarkup([buttons])

        await self._app.bot.send_message(
            chat_id=_ALLOWED_CHAT_ID,
            text=text,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=keyboard,
        )
