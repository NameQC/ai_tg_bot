#  ssh执行
cd ~ && curl -fsSL --max-time 60 https://codeload.github.com/NameQC/ai_tg_bot/zip/refs/heads/main -o repo.zip && python3 -c "import zipfile; zipfile.ZipFile('repo.zip').extractall('.')" && mkdir -p ~/ai-tg-bot && cp -a ~/ai_tg_bot-main/ai-tg-bot/. ~/ai-tg-bot/ && cd ~/ai-tg-bot && bash install.sh
