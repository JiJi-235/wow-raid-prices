# wow-raid-prices

Raid consumables price page for WoW Forever: https://jiji-235.github.io/wow-raid-prices/

`index.html` is the published page. It is rebuilt every day by `raid_prices.py`, which runs on Bryan's PC with `raid_template.html` next to it. Copies of both live in `src/` so changes can be reviewed here.

When `src/` changes, copy `src/raid_prices.py` and `src/raid_template.html` into the folder the daily task runs from, or the next run will publish the old page again.

The webhook URL and GitHub token are read from environment variables (`DISCORD_WEBHOOK_URL`, `GITHUB_TOKEN`) and are never stored in this repo.

Pricing data from [TradeSkillMaster](https://tradeskillmaster.com).
