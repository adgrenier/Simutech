"""Write the script server's config.json from the repository's: each Logger folder moved from
the M: drive (the Donnees_Script_Projet share) to `data_root`, output under the install
folder, and the settings of a 10-minute service (docs/deploy-service.md). Exits 1, writing
nothing, if a Logger folder does not exist there.

    python server_config.py <repo config.json> <server config.json> <data root> <output folder>
"""
import json
import sys
from pathlib import Path

src, dst, data_root, output = sys.argv[1:5]
config = json.loads(Path(src).read_text(encoding="utf-8-sig"))
root = data_root.replace("\\", "/").rstrip("/") + "/"
for log in config["loggers"].values():
    if log["folder"].startswith("M:/"):
        log["folder"] = root + log["folder"][len("M:/"):]
config.update({"output_folder": output.replace("\\", "/"), "listing_cache_hours": 0,
               "settle_seconds": 60, "report_days": 30})

missing = [f"{name}: {log['folder']}" for name, log in config["loggers"].items()
           if not Path(log["folder"]).is_dir()]
for name, log in config["loggers"].items():
    print(f"{name}: {log['folder']}")
if missing:
    sys.exit("Logger folders not found (wrong -DataRoot?):\n  " + "\n  ".join(missing))
Path(dst).write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote {dst}")
