name: Football news bot

on:
  schedule:
    - cron: "*/30 * * * *"   # هر ۳۰ دقیقه
  workflow_dispatch:          # امکان اجرای دستی از تب Actions

permissions:
  contents: write

concurrency:
  group: football-bot
  cancel-in-progress: false

jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip

      - run: pip install -r requirements.txt

      - name: Run bot
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHANNEL: ${{ secrets.TELEGRAM_CHANNEL }}
          # اختیاری: در Settings > Variables می‌توانید این‌ها را تعریف کنید
          FAVORITES: ${{ vars.FAVORITES }}
          CHANNEL_SIGNATURE: ${{ vars.CHANNEL_SIGNATURE }}
          MYMEMORY_EMAIL: ${{ vars.MYMEMORY_EMAIL }}
        run: python bot.py

      - name: Save state
        run: |
          git config user.name "football-bot"
          git config user.email "football-bot@users.noreply.github.com"
          git add seen.json
          git diff --cached --quiet || (git commit -m "update seen list" && git push)
