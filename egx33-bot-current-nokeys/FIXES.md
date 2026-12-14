# EGX33 hardened build (live trading OFF by default)

Server
- Every /api endpoint except /api/health needs header X-API-Token == env EGX33_API_TOKEN. No token configured = server refuses (fail closed).
- Persistent volume mounted at /app/state (db, auto flag, kill file). First boot seeds it from the bundled history db.
- EGX33_LIVE env switch (default 0). Real orders only when EGX33_LIVE=1.
- Orders: signal must be younger than 8h; BUY resized down to fit max order value, real cash and 5% position cap (never raises caps); SELL limited to sellable holdings; limit price must be inside Younit min/max band; same signal never sent twice; typed LIVE required per order; daily order cap; daily loss cap now measured from account equity snapshots (was dead code).
- account_summary now returns "available" (live orders failed closed before).
- New: /api/pnl (returns day/week/month/year/total from equity snapshots, per-stock P&L from broker positions), /api/trades, /api/kill.
- Scan runs every 5 minutes during the open session in server mode, so manual orders get fresh signals.
UI (web/index.html): Arabic RTL, no emojis. Tabs: overview, orders (manual approval), trade log, P&L, control (auto on/off, kill switch).
Not verified: real order submission to Younit; tick sizes; SDK install on Fly build.
