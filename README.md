# promore-coupons
ProMore coupon images

## Telegram posting

Scheduled posts to [@promoredotme](https://t.me/promoredotme) run from `.github/workflows/telegram.yml` (a long-lived runner; the cron is only a watchdog). The channel posts Sun–Thu 08:00–24:00 and Fri–Sat 10:00–25:00 Asia/Riyadh (25:00 is 01:00 the next day) and stays silent outside those hours, including campaign announcements. Slot gaps are 15 minutes at the busiest, and 20 or 30 minutes in quieter windows (`telegram/schedule.json`). Coupons are at most every 60 minutes, AliExpress products at most every 45, and Amazon fills the other slots. Each live Amazon or AliExpress campaign is announced once, then reminded at most once per day inside 12:00–15:00 Asia/Riyadh, and two campaign posts never go out back to back. Mutable state (posted marks, pool cache, slot ledger) lives on the `tg-state` branch.

AliExpress keys stay on the Linux PC. The runner only reads secret-free `aliexpress/pool_cache.json` and `telegram/active_campaigns.json` / `telegram/event_pending.json` from that branch. Schemas are in `aliexpress/make_product_post.py` and `telegram/hourly.py`.

## Analytics

Daily GA4 and Search Console numbers are pulled with no AI by `.github/workflows/analytics.yml` at 06:30 UTC (09:30 Asia/Riyadh). Bots should read `data/analytics/summary.md` only. History is `data/analytics/daily.csv`.

The pull does nothing until the `GOOGLE_SA_JSON` secret exists. Setup: [docs/analytics-setup.md](docs/analytics-setup.md).

## Growth helpers (added 2026-11-30)

- `telegram/joins.py` — runs every runner loop; counts joins/leaves by invite-link name from `chat_member` updates into `tg-state:telegram/joins.json` (counts only, no user data). Joins via the public @username or search show as `username/search`.
- `telegram/share_post.py` — once a day (first slot 19:00–21:29 Riyadh, tracked in `ops.json` key `share`) posts a short "share the channel" message with a share button using the `share-post` invite link.
- X CTAs (`amazon-deals/make_post.py`, `coupons/make_coupon_post.py`) use the `x-posts` invite link.
- Code changes on `main` take effect when the next runner starts (each runner checks out `main` at start; it rotates about every 5h40m). To apply sooner, cancel the in-progress `Telegram-runner` right after a slot posts and dispatch `job=runner`.
