"""PI push tests: Summary files in, events handed to a fake writer out. No PI server needed."""
import json

import numpy as np
import pandas as pd
import pytest

from simutech.pi_push import REPUSH_SECONDS, af_tag, derived_tags, push, resume, tag_map


def make(tmp_path):
    cfg = {"output_folder": str(tmp_path / "out"), "pi_start": "2026-11-30T10:00:00",
           "loggers": {"Tower_Bot": {
               "channels": [{"name": "Bend", "unit": "mV/V", "bands": [{"name": "A", "low_hz": 0.1, "high_hz": 0.3}]},
                            {"name": "Unmapped", "unit": "mV/V"}],
               "pi_tags": {"_comment": "ignored", "Bend": "WEC/Bend"}}}}
    return cfg


def write_day(tmp_path, seconds, std=1.0):
    ts = pd.to_datetime(seconds)
    rows = pd.DataFrame({"timestamp_utc": np.repeat(ts, 2), "channel": ["Bend", "Unmapped"] * len(ts),
                         "mean": 1.0, "ac_rms": 2.0, "std": std, "band_A_rms": 3.0})
    path = tmp_path / "out" / "Tower_Bot" / f"Tower_Bot_{ts[0].date()}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows.to_parquet(path)


def collect():
    sent = []
    return sent, lambda ev: sent.append(ev.copy())


def test_tag_names_derive_from_the_mean_tag(tmp_path):
    assert tag_map(make(tmp_path), "Tower_Bot") == {"Bend": {
        "mean": "WEC/Bend", "ac_rms": "WEC/Bend.ac_rms", "std": "WEC/Bend.std",
        "band_A_rms": "WEC/Bend.band_A_rms"}}
    assert derived_tags(make(tmp_path), ["Tower_Bot"])["WEC/Bend.std"] == ("WEC/Bend", "std")


def test_af_config_string_names_its_tag():
    tag = "SNEEC.WEC001/WNAC.CR6.1.Simutech.Hub.Rot_Az_Z"
    assert af_tag(rf"\\serveur-pi?04027d06-d3e8-4cf7-8acf-5a7d710e8c61\{tag}?7049") == tag
    assert af_tag(rf"\\serveur-pi\{tag}.band_A_rms") == tag + ".band_A_rms"


def test_unknown_channel_in_pi_tags_is_an_error(tmp_path):
    cfg = make(tmp_path)
    cfg["loggers"]["Tower_Bot"]["pi_tags"]["Typo"] = "WEC/Typo"
    with pytest.raises(ValueError, match="Typo"):
        tag_map(cfg, "Tower_Bot")


def test_push_from_pi_start_skips_nan_and_unmapped_then_checkpoints(tmp_path):
    cfg = make(tmp_path)
    write_day(tmp_path, ["2026-11-29 12:00:00"])  # day before pi_start: never read
    write_day(tmp_path, ["2026-11-30 09:59:59", "2026-11-30 10:00:00", "2026-11-30 10:00:01"],
              std=[0.5, 0.5, np.nan, np.nan, 0.7, 0.7])
    sent, write = collect()
    r = push(cfg, "Tower_Bot", write)
    ev = pd.concat(sent)
    assert set(ev.timestamp_utc.astype(str)) == {"2026-11-30 10:00:00", "2026-11-30 10:00:01"}
    assert not ev.tag.str.contains("Unmapped").any()
    assert r["per_tag"] == {"WEC/Bend": 2, "WEC/Bend.ac_rms": 2, "WEC/Bend.band_A_rms": 2, "WEC/Bend.std": 1}
    ckpt = json.loads((tmp_path / "out" / "Tower_Bot" / "pi_checkpoint.json").read_text())
    assert ckpt == {"last_pushed_utc": "2026-11-30 10:00:01"}


def test_next_run_resends_only_the_repush_window_and_new_seconds(tmp_path):
    cfg = make(tmp_path)
    old = pd.Timestamp("2026-11-30 10:00:00")
    write_day(tmp_path, [str(old)])
    push(cfg, "Tower_Bot", collect()[1])
    late = old + pd.Timedelta(seconds=REPUSH_SECONDS + 5)
    write_day(tmp_path, [str(old), str(late)])
    sent, write = collect()
    push(cfg, "Tower_Bot", write)
    assert set(pd.concat(sent).timestamp_utc) == {old, late}  # old is inside the re-send window
    sent, write = collect()
    push(cfg, "Tower_Bot", write)
    assert set(pd.concat(sent).timestamp_utc) == {late}  # old is now older than the window


def test_pi_start_days_starts_n_days_before_the_first_run_then_only_goes_forward(tmp_path):
    cfg = make(tmp_path)
    cfg["pi_start_days"] = 3  # takes over from pi_start
    now = pd.Timestamp("2026-12-05 14:30:00")
    assert resume(cfg, "Tower_Bot", now) == (None, pd.Timestamp("2026-12-02 14:30:00"))
    write_day(tmp_path, ["2026-12-01 12:00:00"])
    write_day(tmp_path, ["2026-12-02 12:00:00", "2026-12-02 16:00:00"])
    write_day(tmp_path, ["2026-12-04 12:00:00"])
    sent, write = collect()
    push(cfg, "Tower_Bot", write, now=now)
    assert set(pd.concat(sent).timestamp_utc.astype(str)) == {"2026-12-02 16:00:00", "2026-12-04 12:00:00"}
    # later runs resume from the checkpoint, however far `now` has moved
    last = pd.Timestamp("2026-12-04 12:00:00")
    assert resume(cfg, "Tower_Bot", now + pd.Timedelta(days=30)) == (last, last - pd.Timedelta(seconds=REPUSH_SECONDS))


def test_start_now_is_fixed_by_the_first_run_so_lagging_data_still_arrives(tmp_path):
    cfg = make(tmp_path)
    cfg["pi_start_days"] = 0  # only values from the first run on, no backlog
    t0 = pd.Timestamp("2026-12-05 14:30:00")
    write_day(tmp_path, ["2026-12-05 14:20:00"])  # backlog, older than the first run
    sent, write = collect()
    assert push(cfg, "Tower_Bot", write, now=t0)["last"] == t0 and sent == []
    write_day(tmp_path, ["2026-12-05 14:20:00", "2026-12-05 14:31:00"])  # arrives minutes later
    sent, write = collect()
    push(cfg, "Tower_Bot", write, now=t0 + pd.Timedelta(minutes=10))
    assert set(pd.concat(sent).timestamp_utc) == {pd.Timestamp("2026-12-05 14:31:00")}


def test_dry_run_counts_but_writes_no_checkpoint(tmp_path):
    cfg = make(tmp_path)
    write_day(tmp_path, ["2026-11-30 10:00:00"])
    r = push(cfg, "Tower_Bot", None)
    assert r["events"] == 4
    assert not (tmp_path / "out" / "Tower_Bot" / "pi_checkpoint.json").exists()
