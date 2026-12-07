# Analytics pull setup

Daily GA4 and Search Console numbers are pulled with no AI by
[`.github/workflows/analytics.yml`](../.github/workflows/analytics.yml)
at 06:30 UTC (09:30 Asia/Riyadh). The job writes two files and nothing else:

| File | What it is |
| --- | --- |
| `data/analytics/summary.md` | Short summary for bots. Replaced each run. Kept at 40 lines or fewer. |
| `data/analytics/daily.csv` | One row per GA4 report date (yesterday in Asia/Riyadh). A re-run updates that date and does not delete older dates. |

Bots should read `data/analytics/summary.md` only. The workflow does not call an LLM.
Until `GOOGLE_SA_JSON` exists, the pull job exits 1 and does not change those files.

There is no Telegram alert. `TG_BOT_TOKEN` posts to the public channel; it is not an alerts channel.

## Secret and variable names

| Name | Kind | Required | Default if unset |
| --- | --- | --- | --- |
| `GOOGLE_SA_JSON` | Actions **secret** | yes | none — the job fails |
| `GA4_PROPERTY_ID` | Actions **variable**, or secret of the same name if the variable is empty | no | `375820265` |
| `GSC_SITE_URL` | Actions **variable**, or secret of the same name if the variable is empty | no | `sc-domain:promore.me` |

`GSC_SITE_URL` must be the Search Console property string, not a bare domain:

- domain property: `sc-domain:promore.me`
- URL-prefix property: `https://www.promore.me/` (trailing slash)

The checked-in default is the domain property. If the API returns 403, the property string does not match a property the service account can open. Switch the variable to the other form. Do not guess inside the script.

Resolution order for the property id and the site is: Actions variable, then secret of the same name, then the default above.

## 1. Google Cloud project and APIs

1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Create a project or select one, for example `promore-analytics`.
3. **APIs & Services → Library**.
4. Enable **Google Analytics Data API** (`analyticsdata.googleapis.com`). This is the GA4 Data API. Enabling only the older Universal Analytics / Analytics Reporting API is not enough.
5. Enable **Google Search Console API** (`searchconsole.googleapis.com`).
6. Both APIs must be enabled on the same project that owns the service account.

No project IAM role is required. Do not make the service account Editor or Owner on the Cloud project. Access is granted inside GA4 and Search Console.

## 2. Service account and JSON key

1. **IAM & Admin → Service Accounts → Create service account**.
2. Name: `promore-analytics-reader`.
3. Skip the optional project-role grant. Finish.
4. Open the service account → **Keys → Add key → Create new key → JSON**. Download the file.
5. The JSON `client_email` looks like `promore-analytics-reader@PROJECT.iam.gserviceaccount.com`. You will paste that address into GA4 and Search Console.
6. The JSON `type` must be `service_account`.

Keep the file out of git. This repo ignores `.env` files. Do not commit the key, do not put it in the workflow file, and do not print it in logs.

## 3. GA4 Viewer

1. Open [Google Analytics](https://analytics.google.com/) → **Admin** (gear).
2. In the property column, open **Property settings** and confirm the property ID is **375820265**.
3. **Property access management → + → Add users**.
4. Email: the service account `client_email`.
5. Role: **Viewer**.
6. Uncheck **Notify new users by email** (a service account does not read mail).
7. Add.

Viewer is enough for the Analytics Data API read used here.

## 4. Search Console user

1. Open [Search Console](https://search.google.com/search-console) and select the promore.me property.
2. **Settings → Users and permissions → Add user**.
3. Email: the same service account `client_email`.
4. Permission: **Restricted** (read) is enough. Full is also fine.
5. The property you add the user to must be the one named by `GSC_SITE_URL`:
   - a **Domain** property (`promore.me`) is `sc-domain:promore.me`
   - a **URL-prefix** property is the exact prefix, usually `https://www.promore.me/`
6. Access can take a few minutes to apply.

The site is Blogger at `www.promore.me`. The coupon page path used in the summary, when it appears in the API data, is `/p/discount-codes.html`. The GA4 event counted is `copy_coupon`. Hits whose hostname or page contains `draft.blogger.com` are excluded.

A per-coupon breakdown is included only when the GA4 property has a custom dimension whose API name contains `coupon` (usually `customEvent:...`). If it does not, the summary says so and still reports `copy_coupon` by page. The job does not invent a coupon code.

## 5. GitHub Actions secret

1. Repo **Settings → Secrets and variables → Actions**.
2. **New repository secret**.
   - Name: `GOOGLE_SA_JSON`
   - Value: the entire JSON key file, including `{` and `}`.
3. Optional **Variables** (not secrets) on the same page:
   - `GA4_PROPERTY_ID` = `375820265`
   - `GSC_SITE_URL` = `sc-domain:promore.me` or `https://www.promore.me/`
4. Leave the variables unset to use those defaults.
5. Delete the JSON file from your laptop after it is stored, or keep it in a password manager.

## 6. First run

After this file is on the default branch:

1. **Actions → Analytics pull → Run workflow**.
2. A successful run commits `data/analytics/summary.md` and `data/analytics/daily.csv` only when they changed. The commit author is `github-actions[bot]`.
3. If the push is rejected, allow `github-actions[bot]` to push to the default branch. Branch protection can block the token even when the API pull succeeded.

The scheduled run is `30 6 * * *` (06:30 UTC, 09:30 Asia/Riyadh), after yesterday in Riyadh has closed. Search Console is read as final data and usually lags 2–3 days. The summary prints that date and the lag. If final data is empty, the job retries `dataState=all` and says so. If an API returns no rows, the file says `no data` and the CSV cell is blank. Zeros are written only when the API returns zeros. CTR and average position are left as `n/a` when impressions are 0.

## What the summary contains

- GA4 users, sessions, and pageviews for yesterday, with day-over-day and week-over-week deltas, plus a 7-day total against the previous 7 days.
- `copy_coupon` for the same windows, by page, and by coupon dimension when one exists.
- Yesterday's traffic channels (session default channel group).
- Search Console clicks, impressions, CTR, and average position for the latest day, the 7 days ending that day (vs the previous 7), and the 28 days ending that day.
- Top 5 queries and top 5 pages.
- SEO opportunities over those 28 days: impressions ≥ 50 and CTR < 2%, or average position 8–20 with impressions ≥ 20.
- Anomalies: a drop strictly greater than 30% versus a non-zero baseline. A 30.0% drop is not flagged.

## Local check

The formatter is tested on sample data with no network and no secret:

```bash
python3 analytics/test_summary.py
```

A local pull, if you have a key file:

```bash
GOOGLE_SA_JSON="$(cat /path/to/key.json)" python3 analytics/pull.py
```

That writes the same two files in the working tree. Do not commit the key.
