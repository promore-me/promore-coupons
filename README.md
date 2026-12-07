# promore-coupons
ProMore coupon images

## Telegram posting

Scheduled posts to [@promoredotme](https://t.me/promoredotme) run from `.github/workflows/telegram.yml` every 10 minutes (Asia/Riyadh). Mutable state (posted marks, pool cache, slot ledger) lives on the `tg-state` branch.

## Analytics

Daily GA4 and Search Console numbers are pulled with no AI by `.github/workflows/analytics.yml` at 06:30 UTC (09:30 Asia/Riyadh). Bots should read `data/analytics/summary.md` only. History is `data/analytics/daily.csv`.

The pull does nothing until the `GOOGLE_SA_JSON` secret exists. Setup: [docs/analytics-setup.md](docs/analytics-setup.md).

## Growth helpers (added 2026-11-30)

- `telegram/joins.py` — runs every runner loop; counts joins/leaves by invite-link name from `chat_member` updates into `tg-state:telegram/joins.json` (counts only, no user data). Joins via the public @username or search show as `username/search`.
- `telegram/share_post.py` — once a day (first slot 19:00–21:29 Riyadh, tracked in `ops.json` key `share`) posts a short "share the channel" message with a share button using the `share-post` invite link.
- X CTAs (`amazon-deals/make_post.py`, `coupons/make_coupon_post.py`) use the `x-posts` invite link.
- Code changes on `main` take effect when the next runner starts (each runner checks out `main` at start; it rotates about every 5h40m). To apply sooner, cancel the in-progress `Telegram-runner` right after a slot posts and dispatch `job=runner`.
