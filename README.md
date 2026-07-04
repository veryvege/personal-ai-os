# personal-ai-os — Action Center (online)

Daily GitHub Action fetches prices (one Yahoo spark call), rebuilds the Action
Center + daily brief, and deploys to GitHub Pages. Laptop not required.

**Privacy model**
- `site/payload.enc.json` — full detail (amounts), AES-256-GCM encrypted with
  your passphrase (PBKDF2-SHA256, 200k iterations). Decrypted only in your
  browser when you enter the passphrase.
- `site/brief-public.json` — plaintext but **percentages only, no amounts**.
  This is what the Claude scheduled task reads.
- Holdings are a GitHub **secret**, never committed to the repo.

## Setup (one-time, ~10 min)

1. Create a repo (private if you have Pro; public is acceptable — nothing
   sensitive is committed). Push the contents of this `publish/` folder.
2. Repo → Settings → Secrets and variables → Actions → New repository secret:
   - `HOLDINGS_JSON` — paste the full contents of `investing/inputs/holdings.json`
   - `SITE_PASSPHRASE` — a strong passphrase you'll remember (this decrypts the page)
3. Repo → Settings → Pages → Source: **GitHub Actions**.
4. Actions tab → run **daily-action-center** once manually (workflow_dispatch).
5. Open `https://<user>.github.io/<repo>/` on your iPhone, enter the passphrase,
   and Add to Home Screen. Runs daily at 07:00 MYT after that.

## Daily iPhone message (Claude app)

In the **Claude iPhone app** (or claude.ai — must be created there, not in
Cowork, so it runs in the cloud), create a scheduled task, daily 07:15 MYT:

> Fetch https://<user>.github.io/<repo>/brief-public.json and give me my
> morning investing brief: today's P/L %, top movers, any triggered alerts,
> open decisions, and news headlines. Information only — never phrase
> anything as an instruction to trade. If the as_of date is not today,
> tell me the pipeline did not run.

## Keeping data in sync

- Holdings change (new statement) → update `investing/inputs/holdings.json`
  locally AND re-paste it into the `HOLDINGS_JSON` secret.
- Watchlist / news → edit `data/watchlist.json` / `data/news.json` in the repo
  (Cowork pushes them when the laptop is on; news items expire after 14 days).
- Ticks/holds/comments made on the page live in that browser's localStorage.
  Use "Copy status export for Claude" and paste the exported JSON into a
  Cowork/Claude Code chat - it merges the `statuses` map into
  `data/status.json` in the repo. The next daily build reads that file and
  bakes each decision's status/comment into the payload, so a hold/done set
  on one device (or day) carries forward everywhere instead of resetting
  to "open" each morning.
