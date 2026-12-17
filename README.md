# wow-raid-prices

Raid consumables price page for WoW Forever: https://jiji-235.github.io/wow-raid-prices/

`index.html` is the published page. `src/raid_prices.py` builds it from `src/raid_template.html` and the realm's TradeSkillMaster prices, then edits one Discord message with the costs by role.

## Automatic updates on GitHub

`.github/workflows/update-prices.yml` runs every 3 hours. It only downloads TSM's file when TSM has published a new one, and only rebuilds the page and edits Discord when the prices are from a new scan. It commits `index.html` and the `state/` folder (the Discord message id and the time of the last TSM scan). TSM's own data file is never committed.

Settings live in the repo, under Settings > Secrets and variables > Actions:

- Secret `DISCORD_WEBHOOK_URL`: the Discord webhook. Never put it in a file.
- Variable `DISCORD_MESSAGE_ID` (optional): the id of the Discord message to keep editing, so the first run edits it instead of posting a new one.
- Variables `TSM_REALM`, `TSM_REGION`, `TSM_GAME` (optional): defaults are `pvp-horde`, `us` and `forever`.

To run it now, open Actions > Update prices > Run workflow. Tick "force" to rebuild even if TSM has nothing new.

## Running it on a PC

The same script still runs on a PC with `DISCORD_WEBHOOK_URL`, `TSM_REALM`, `GITHUB_TOKEN` and `GITHUB_REPO` set as environment variables. `python raid_prices.py --dry` shows the Discord text without posting. Don't run the PC's daily task and the GitHub schedule at the same time.

Pricing data from [TradeSkillMaster](https://tradeskillmaster.com).
