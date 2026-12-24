# Trading Labs: Discord news bot

Every 15 minutes it posts the newest crypto and stock headlines to your Discord as branded cards. It also posts price alerts when BTC, ETH or SOL move 5%+ in 24h, and a ☀️ Morning Market Brief every day at 8am New York time. It runs free on GitHub; your computer doesn't need to be on.

## 1. Make the Discord webhooks (5 min)

For each channel you want (for example `#crypto-news`, `#stock-news`, `#price-alerts`, `#morning-brief`):

1. Open the channel's ⚙️ **Edit Channel** → **Integrations** → **Webhooks** → **New Webhook**.
2. Name it **Trading Labs** and upload `logo-tradinglabs.png` (in this folder) as its picture.
3. Click **Copy Webhook URL**.

You can use one channel for everything. In that case make one webhook and use it as `DISCORD_WEBHOOK`.

Treat webhook URLs like passwords: anyone who has one can post in that channel.

## 2. Put the bot on GitHub (10 min)

1. Create a free account at github.com and create a **new public repository**, e.g. `aft-newsbot`.
   - A public repo gets unlimited free Actions minutes. Your webhooks and keys stay hidden in Secrets.
   - A private repo only gets 2,000 free minutes a month. If you use a private repo, change `*/15` to `*/30` in `.github/workflows/news.yml`.
2. Upload everything in this folder, including the hidden `.github` folder. The easiest way is GitHub Desktop: **Add existing repository** → **Publish**.
3. In the repo, go to **Settings** → **Secrets and variables** → **Actions** → **New repository secret**, and add:

| Secret | What it is |
|---|---|
| `DISCORD_WEBHOOK_CRYPTO` | webhook for crypto news |
| `DISCORD_WEBHOOK_STOCKS` | webhook for stock news |
| `DISCORD_WEBHOOK_ALERTS` | *(optional)* price alerts; defaults to the crypto channel |
| `DISCORD_WEBHOOK_BRIEF` | *(optional)* morning brief |
| `DISCORD_WEBHOOK_LEARN` / `_GENERAL` / `_QUESTIONS` / `_SETUPS` | *(optional)* lessons and conversation starters; a channel without its secret is skipped |
| `DISCORD_WEBHOOK` | *(optional)* one webhook used for anything not set above |
| `ANTHROPIC_API_KEY` | *(optional)* adds an AI "Why it matters" line to each headline and an AI overview in the morning brief |

4. Go to the **Actions** tab, enable workflows, open **Discord news** and click **Run workflow** to test.
   - The first run posts only the 3 newest stories per category. After that it posts only new ones.
   - Tick **Post the morning brief now** to test the brief.

## AI summaries (optional)

Create a key at console.anthropic.com → **API Keys** and save it as the `ANTHROPIC_API_KEY` secret.

The bot uses Claude Opus 5.5. Expect roughly $1 a day on a busy news day. To make it about 40× cheaper, change `MODEL` in `bot.py` to `claude-haiku-5-5`.

Without a key, the bot posts each headline with the source's own short description.

## Settings

Change these in `bot.py`, or as repo **Variables** where marked:

- **`FEEDS`:** add or remove news sources (any RSS feed works).
- **`KEYWORDS`** (Variable): comma-separated words. Only headlines that contain one are posted, e.g. `bitcoin,ethereum,fed,nasdaq,earnings`.
- **`ALERT_PCT`:** the 24h move that triggers a price alert (default 5).
- **`BRIEF_HOUR_UTC`:** when the brief posts (13 = 8am New York).
- **`MAX_POSTS_PER_CATEGORY`:** the most headlines posted per run, so busy hours don't flood the channel (default 4).
- **`COMMUNITY_EVERY_H`** (Variable): hours between lessons and conversation starters (default 3). The channels take turns. Edit the texts in `community.json`.
- **`COINS`:** which coins get price alerts.
- **`LOGO_URL`** (Variable): an image URL that overrides the webhook's picture.

## Test locally

```bash
python3 bot.py --dry-run --brief
```

This prints what it would post. It sends nothing and saves nothing.
