"""Stage 2: push each Logger's 1 s Summaries to PI through the AF SDK.

Tags, per Channel listed in the Logger's `pi_tags` (Channel -> existing PI tag):

    <tag>                    mean
    <tag>.ac_rms, <tag>.std  ac_rms, std
    <tag>.band_<name>_rms    one per band configured on the Channel

Channels without a `pi_tags` entry are not pushed. A second with no valid sample has no
Summary row and so no PI event; a NaN statistic (std of one sample) is skipped too.

Forward only: `<output_folder>/<Logger>/pi_checkpoint.json` holds the last UTC second pushed,
and each run goes on from there (catching up any downtime). A Logger without that checkpoint
starts `pi_start_days` days before its first run (0: only values from that run on), or at the
fixed `pi_start` (naive UTC) if `pi_start_days` is not set; the first real run records that
start in the checkpoint at once, and nothing earlier is ever sent. Each run re-sends the
`REPUSH_SECONDS` before the checkpoint, because the second at a Raw file boundary is
rewritten by the later file; values are written with Replace, so re-sending is safe. The
window is kept short because every re-sent value is an out-of-order edit in the PI archive.

Run (condenses each Logger from the day it resumes at, then pushes):

    python -m simutech.pi_push --config config.json [--logger NAME ...] [--dry-run]
    python -m simutech.pi_push --config config.json --create-tags [--dry-run]

`--create-tags` creates the missing derived tags (attributes and security copied from the mean
tag) and, when the config has `af_root` (an AF element path), adds them to AF as child
attributes of the attribute that references the mean tag (see `add_af_attributes`).
`--dry-run` writes nothing to PI or AF: it lists each tag with its value count (push) or what
`--create-tags` would create. Needs pythonnet and the AF SDK.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd

from .condense import condense

CHECKPOINT = "pi_checkpoint.json"
REPUSH_SECONDS = 5
CHUNK = 50_000  # values per UpdateValues call
EPOCH_TICKS = 621_355_968_000_000_000  # .NET ticks at 1970-01-01
AFSDK_DLL = Path(os.environ.get("PIHOME", r"C:\Program Files (x86)\PIPC"),
                 "AF", "PublicAssemblies", "4.0", "OSIsoft.AFSDK.dll")
COPIED_ATTRIBUTES = ("pointtype", "pointsource", "compressing", "excdev", "step", "zero", "span",
                     "location1", "engunits", "archiving", "datasecurity", "ptsecurity")


def tag_map(config: dict, logger: str) -> dict[str, dict[str, str]]:
    """{Channel: {Summary column: PI tag}} for the Logger's `pi_tags`."""
    log = config["loggers"][logger]
    bands: dict[str, set] = {}
    for m in log.get("channel_mappings") or [{"channels": log.get("channels", [])}]:
        for ch in m["channels"]:
            bands.setdefault(ch["name"], set()).update(b["name"] for b in ch.get("bands", []))
    out = {}
    for channel, tag in log.get("pi_tags", {}).items():
        if channel.startswith("_"):
            continue
        if channel not in bands:
            raise ValueError(f"{logger}: pi_tags names unknown Channel {channel!r}")
        out[channel] = {"mean": tag, "ac_rms": f"{tag}.ac_rms", "std": f"{tag}.std",
                        **{f"band_{b}_rms": f"{tag}.band_{b}_rms" for b in sorted(bands[channel])}}
    return out


def events(summary: pd.DataFrame, tags: dict, since: pd.Timestamp) -> pd.DataFrame:
    """(tag, timestamp_utc, value) for the mapped Summary rows at or after `since`, NaN dropped."""
    s = summary[(summary.timestamp_utc >= since) & summary.channel.isin(tags)]
    parts = [pd.DataFrame({"tag": tag, "timestamp_utc": g.timestamp_utc, "value": g[col]})
             for channel, g in s.groupby("channel") for col, tag in tags[channel].items() if col in g]
    if not parts:
        return pd.DataFrame({"tag": [], "timestamp_utc": pd.to_datetime([]), "value": []})
    return pd.concat(parts, ignore_index=True).dropna(subset=["value"])


def resume(config: dict, logger: str, now: pd.Timestamp | None = None) -> tuple:
    """(last second pushed or None, first second to send) for the Logger: from its PI
    checkpoint, else `pi_start_days` days before `now` (default: now), else `pi_start`."""
    try:
        ckpt = Path(config["output_folder"]) / logger / CHECKPOINT
        last = pd.Timestamp(json.loads(ckpt.read_text(encoding="utf-8"))["last_pushed_utc"])
        return last, last - pd.Timedelta(seconds=REPUSH_SECONDS)
    except FileNotFoundError:
        pass
    if config.get("pi_start_days") is not None:
        now = pd.Timestamp.now("UTC").tz_localize(None) if now is None else now
        return None, (now - pd.Timedelta(days=config["pi_start_days"])).floor("s")
    return None, pd.Timestamp(config["pi_start"])


def push(config: dict, logger: str, write=None, progress=None, now: pd.Timestamp | None = None) -> dict:
    """Send the Logger's Summary seconds from `resume` on through `write(events)`, oldest day
    first, saving the checkpoint after each day. With `write` None (dry run) nothing is sent
    and the checkpoint is left alone.
    Returns {"events": n, "last": last second sent or None, "per_tag": {tag: n}}."""
    out_dir = Path(config["output_folder"]) / logger
    ckpt = out_dir / CHECKPOINT
    tags = tag_map(config, logger)
    last, since = resume(config, logger, now)
    if last is None and write is not None:
        # first real run: fix the start now, or a start of "now" would move with every run
        # while the data (minutes behind) never catches up with it
        last = since
        _save_checkpoint(ckpt, last)
    per_tag: dict[str, int] = {}
    for path in sorted(out_dir.glob(f"{logger}_????-??-??.parquet")):
        if path.stem[-10:] < str(since.date()):
            continue
        ev = events(pd.read_parquet(path), tags, since)
        if ev.empty:
            continue
        for tag, n in ev.tag.value_counts().items():
            per_tag[tag] = per_tag.get(tag, 0) + int(n)
        newest = ev.timestamp_utc.max()
        last = newest if last is None else max(last, newest)
        if write is None:
            continue
        for i in range(0, len(ev), CHUNK):
            write(ev.iloc[i:i + CHUNK])
        _save_checkpoint(ckpt, last)
        if progress:
            progress(f"{path.name}: {len(ev)} values sent")
    return {"events": sum(per_tag.values()), "last": last, "per_tag": per_tag}


def _save_checkpoint(path: Path, last: pd.Timestamp) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_pushed_utc": str(last)}), encoding="utf-8")
    tmp.replace(path)


class PIWriter:
    """One PI Data Archive through the AF SDK. Calling it writes events with Replace,
    unbuffered so the Data Archive's errors come back to the caller."""

    def __init__(self, server: str):
        import clr  # pythonnet
        clr.AddReference(str(AFSDK_DLL))
        from OSIsoft.AF.PI import PIPoint, PIServers
        self._PIPoint = PIPoint
        self.server = PIServers()[server]
        if self.server is None:
            raise ValueError(f"PI server {server!r} is not known on this machine")
        self.server.Connect()
        self._points: dict = {}

    def point(self, tag: str):
        if tag not in self._points:
            self._points[tag] = self._PIPoint.FindPIPoint(self.server, tag)  # raises if missing
        return self._points[tag]

    def exists(self, tag: str) -> bool:
        try:
            self.point(tag)
            return True
        except Exception:  # PIPointInvalidException from .NET
            return False

    def create(self, tag: str, like: str, descriptor: str) -> None:
        """Create `tag` with the attributes of existing tag `like`."""
        from System import Object, String
        from System.Collections.Generic import Dictionary
        src = self.point(like)
        src.LoadAttributes(list(COPIED_ATTRIBUTES))
        attrs = Dictionary[String, Object]()
        for a in COPIED_ATTRIBUTES:
            attrs[a] = src.GetAttribute(a)
        attrs["descriptor"] = descriptor
        self._points[tag] = self.server.CreatePIPoint(tag, attrs)

    def __call__(self, events: pd.DataFrame) -> None:
        from OSIsoft.AF.Asset import AFValue
        from OSIsoft.AF.Data import AFBufferOption, AFUpdateOption
        from OSIsoft.AF.Time import AFTime
        from System import DateTime, DateTimeKind
        from System.Collections.Generic import List
        ticks = events.timestamp_utc.astype("datetime64[ns]").astype("int64") // 100 + EPOCH_TICKS
        values = List[AFValue]()
        for tag, t, v in zip(events.tag, ticks, events.value):
            av = AFValue(float(v), AFTime(DateTime(int(t), DateTimeKind.Utc)))
            av.PIPoint = self.point(tag)
            values.Add(av)
        errors = self.server.UpdateValues(values, AFUpdateOption.Replace, AFBufferOption.DoNotBuffer)
        if errors is not None and errors.HasErrors:
            sample = [f"{kv.Key.PIPoint.Name} {kv.Key.Timestamp}: {kv.Value.Message}"
                      for _, kv in zip(range(3), errors.Errors)]
            raise RuntimeError(f"PI rejected {errors.Errors.Count} of {values.Count} values: {sample}")


def add_af_attributes(config: dict, loggers: list[str], dry_run: bool = False, progress=None) -> int:
    """Add each derived tag to AF as a child attribute, named after its Summary column, of the
    attribute that references its mean tag anywhere under the `af_root` element (e.g.
    Simutech_1HZ|Rot_Az_X|band_A_rms). Existing ones are left alone; one check-in at the end.
    Returns how many were added (with `dry_run`: are missing, and nothing changes)."""
    import clr  # pythonnet
    clr.AddReference(str(AFSDK_DLL))
    from OSIsoft.AF import AFObject
    from System import Single
    root = AFObject.FindObject(config["af_root"])
    if root is None:
        raise ValueError(f"af_root {config['af_root']!r} not found in AF")
    by_tag, stack = {}, [root]
    while stack:
        el = stack.pop()
        stack.extend(el.Elements)
        for a in el.Attributes:
            if a.DataReferencePlugIn is not None and a.DataReferencePlugIn.Name == "PI Point":
                by_tag[af_tag(a.ConfigString).lower()] = a
    n = 0
    for tag, (mean, col) in derived_tags(config, loggers).items():
        parent = by_tag.get(mean.lower())
        if parent is None:
            raise ValueError(f"no AF attribute under af_root references mean tag {mean}")
        if parent.Attributes[col] is not None:
            continue
        n += 1
        if progress:
            progress(f"{'would add' if dry_run else 'adding'} {parent.GetPath()}|{col} -> {tag}")
        if not dry_run:
            child = parent.Attributes.Add(col)
            child.Type = clr.GetClrType(Single)
            child.DataReferencePlugIn = root.PISystem.DataReferencePlugIns["PI Point"]
            child.ConfigString = rf"\\{config['pi_server']}\{tag}"
    if n and not dry_run:
        root.Database.CheckIn()
    return n


def af_tag(config_string: str) -> str:
    r"""PI tag of a PI Point data reference config string, `\\server[?id]\tag[?id]`."""
    return config_string.split("\\")[-1].split("?")[0]


def derived_tags(config: dict, loggers: list[str]) -> dict[str, tuple[str, str]]:
    """{derived tag: (mean tag it is modelled on, Summary column)} for the Loggers."""
    return {tag: (cols["mean"], col)
            for name in loggers for cols in tag_map(config, name).values()
            for col, tag in cols.items() if col != "mean"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="simutech.pi_push",
                                 description="Condense each Logger's new Raw files, then push its 1 s Summaries to PI.")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--logger", action="append", help="Logger to run (repeatable; default: all with pi_tags)")
    ap.add_argument("--dry-run", action="store_true", help="write nothing to PI; list what would be written")
    ap.add_argument("--create-tags", action="store_true", help="create the missing derived tags, then stop")
    args = ap.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8-sig"))
    loggers = args.logger or [n for n, log in config["loggers"].items() if log.get("pi_tags")]

    if args.create_tags:
        pi = PIWriter(config["pi_server"])
        missing = {t: v for t, v in derived_tags(config, loggers).items() if not pi.exists(t)}
        for tag, (like, col) in missing.items():
            print(("would create " if args.dry_run else "creating ") + tag, flush=True)
            if not args.dry_run:
                pi.create(tag, like, f"1 Second simutech {col}")
        print(f"{len(missing)} derived tags {'missing' if args.dry_run else 'created'}", flush=True)
        if config.get("af_root"):
            n = add_af_attributes(config, loggers, args.dry_run, progress=lambda m: print(m, flush=True))
            print(f"{n} AF attributes {'missing' if args.dry_run else 'added'}", flush=True)
        return 0

    write = None if args.dry_run else PIWriter(config["pi_server"])
    now = pd.Timestamp.now("UTC").tz_localize(None)
    failures = 0
    for i, name in enumerate(loggers, 1):
        start = str(resume(config, name, now)[1].date())  # condense only what is still to send
        print(f"[{i}/{len(loggers)}] {name}: condensing from {start}", flush=True)
        result = condense(config, None, name, start_date=start, progress=lambda m: print("  " + m, flush=True))
        failures += len(result.failed)
        for path, err in result.failed:
            print(f"  FAILED {path}: {err}", file=sys.stderr, flush=True)
        r = push(config, name, write, progress=lambda m: print("  " + m, flush=True), now=now)
        print(f"[{i}/{len(loggers)}] {name}: {r['events']} values "
              f"{'to write' if write is None else 'written'}, last second {r['last']}", flush=True)
        if write is None:
            for tag, n in sorted(r["per_tag"].items()):
                print(f"  {n:>8}  {tag}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
