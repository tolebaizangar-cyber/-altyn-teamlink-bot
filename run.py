import zipfile, runpy
zipfile.ZipFile("bot-update.zip").extractall(".")
runpy.run_path("bot.py", run_name="__main__")
