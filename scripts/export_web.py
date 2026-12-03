"""Export compact JSON for the qiankun.co.uk case-study page, and the hedge backtest
and spark-spread numbers the README quotes (output/hedge_backtest.json,
output/de_spark_spread_summary.json)."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from powerfund import hedge as H
from powerfund import metrics as m
from scripts.run_analysis import END, MARKETS, START, load
from powerfund.data import fetch_fuels

OUT = Path(__file__).resolve().parent.parent / "output" / "web"


def r(x, n=3):
    return None if pd.isna(x) else round(float(x), n)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    fuels = fetch_fuels(START, END)
    data = {mk: load(mk, fuels) for mk in MARKETS}
    months = pd.date_range(START, END, freq="MS")
    labels = [d.strftime("%b %y") for d in months]

    capture = {}
    for mk, df in data.items():
        g = df.groupby(df.index.tz_localize(None).to_period("M"))
        capture[mk] = [r(m.capture_rate(x["price"], x["solar"])) for _, x in g]

    yearly = pd.read_csv(Path(__file__).resolve().parent.parent / "output" / "yearly_fundamentals.csv")
    regs = json.loads((Path(__file__).resolve().parent.parent / "output" / "price_regression.json").read_text())

    # Clean spark spread, Germany: monthly baseload vs peak (Mon-Fri 08:00-20:00 CET)
    de = data["DE"].copy()
    peak = (de.index.dayofweek < 5) & (de.index.hour >= 8) & (de.index.hour < 20)
    de["css"] = de["price"] - de["srmc"]
    mon = de.index.tz_localize(None).to_period("M")
    css_base = de.groupby(mon)["css"].mean()
    css_peak = de[peak].groupby(mon[peak])["css"].mean()

    # Hour-of-day CSS profile (CET), Germany, by year: the gas plant's duck curve
    yrs = de.index.year
    css_hour = {int(yy): [r(v, 1) for v in de[yrs == yy].groupby(de[yrs == yy].index.hour)["css"].mean()] for yy in (2023, 2025)}
    css_pos_share = {int(k): r(v) for k, v in (de["css"] > 0).groupby(yrs).mean().items()}
    css_pos_mean = {int(k): r(v, 1) for k, v in de[de["css"] > 0].groupby(yrs[de["css"] > 0])["css"].mean().items()}

    # Merit order: Germany Q3 2026 hourly
    q = de.loc["2026-07-01":"2026-09-30"]
    scatter = [[r(a / 1000, 2), r(p, 1), r(s, 1)] for a, p, s in zip(q["residual_load"], q["price"], q["srmc"])]

    # Hedge backtest: notional 100 MW German solar asset, monthly baseload hedge
    mon_asset = H.monthly_asset(data["DE"], H.fetch_capacity("de"))
    e = H.add_expectations(mon_asset)
    sweep = H.hedge_ratio_sweep(e)
    sens = {}
    for name, fwd in {
        "prev_month": mon_asset["baseload"].shift(1),
        "trailing_3m": mon_asset["baseload"].rolling(3).mean().shift(1),
        "seasonal": mon_asset["baseload"].shift(1) * (mon_asset["baseload"].shift(12) / mon_asset["baseload"].shift(13)),
    }.items():
        alt = mon_asset.copy()
        alt["forward"] = fwd
        alt["exp_capture"] = mon_asset["capture"].shift(12)
        alt["exp_gen_mwh"] = mon_asset["capacity_factor"].shift(12) * 100 * mon_asset["hours"]
        alt["budget"] = alt["exp_gen_mwh"] * alt["forward"] * alt["exp_capture"]
        alt = alt.dropna()
        sw = H.hedge_ratio_sweep(alt)
        best = sw.loc[sw["std"].idxmin()]
        sens[name] = {"best_h": r(best["hedge_ratio"], 1), "best_std": r(best["std"]), "unhedged_std": r(sw.iloc[0]["std"]),
                      "decomposition": {k: r(v) for k, v in H.risk_decomposition(alt).items()}}
    value_based = H.budget_variance(e, e["exp_capture"])
    hedge = {
        "months": [d.strftime("%b %y") for d in e.index],
        "sweep": sweep.round(4).to_dict(orient="list"),
        "valueBased": {"std": r(value_based.std()), "worst": r(value_based.min()), "mean_h": r(e["exp_capture"].mean())},
        "decomposition": {k: r(v) for k, v in H.risk_decomposition(e).items()},
        "varianceUnhedged": [r(v) for v in H.budget_variance(e, 0.0)],
        "varianceHedged": [r(v) for v in H.budget_variance(e, 1.0)],
        "sensitivity": sens,
    }

    out = {
        "months": labels,
        "solarCapture": capture,
        "yearly": yearly.to_dict(orient="records"),
        "regression": regs,
        "cssBase": [r(v, 1) for v in css_base],
        "cssPeak": [r(v, 1) for v in css_peak],
        "cssPeakShareMonthsPositive": r((css_peak > 0).mean(), 3),
        "cssBaseShareMonthsPositive": r((css_base > 0).mean(), 3),
        "meritQ3_2026": scatter,
        "cssByHour": css_hour,
        "cssPositiveShare": css_pos_share,
        "cssPositiveMean": css_pos_mean,
        "hedge": hedge,
    }
    (OUT / "power-fundamentals.json").write_text(json.dumps(out, separators=(",", ":")))

    # Numbers quoted in the README, outside the web export so its keys stay as they are
    v0, v1 = H.budget_variance(e, 0.0), H.budget_variance(e, 1.0)
    cap_price = e["capture"] * e["baseload"]
    table = sweep.assign(label=[f"{h:.0%}" for h in sweep["hedge_ratio"]])
    table = pd.concat([table, pd.DataFrame([{
        "hedge_ratio": float(e["exp_capture"].mean()), "std": float(value_based.std()),
        "worst": float(value_based.min()), "mean": float(value_based.mean()), "label": "capture-weighted"}])])
    readme = {
        "months": int(len(e)),
        "table": table.round(4).to_dict(orient="records"),
        "std_cut_at_100pct": r(1 - v1.std() / v0.std()),
        "variance_cut_at_100pct": r(1 - v1.var() / v0.var()),
        "mean_forward_minus_realised_baseload": r((e["forward"] - e["baseload"]).mean(), 2),
        "capture_price_on_baseload_slope": r(np.polyfit(e["baseload"], cap_price, 1)[0]),
        "corr_price_and_capture_surprise": r(np.corrcoef(
            np.log(e["baseload"] / e["forward"]), np.log(e["capture"] / e["exp_capture"]))[0, 1]),
        "best_hedge_ratio_by_forward_proxy": {k: v["best_h"] for k, v in sens.items()},
        "decomposition_by_forward_proxy": {k: v["decomposition"] for k, v in sens.items()},
    }
    (OUT.parent / "hedge_backtest.json").write_text(json.dumps(readme, indent=2))
    peak_y = css_peak.groupby(css_peak.index.year).mean()
    base_y = de.groupby(yrs)["css"].mean()
    hour_y = de.groupby([yrs, de.index.hour])["css"].mean().unstack()
    spark = {
        "css_baseload_mean_by_year": {int(k): r(v, 1) for k, v in base_y.items()},
        "css_peak_monthly_mean_by_year": {int(k): r(v, 1) for k, v in peak_y.items()},
        "css_mean_at_13h": {int(k): r(v, 1) for k, v in hour_y[13].items()},
        "css_mean_at_19h": {int(k): r(v, 1) for k, v in hour_y[19].items()},
        "share_hours_css_positive": css_pos_share,
        "mean_css_when_positive": css_pos_mean,
    }
    (OUT.parent / "de_spark_spread_summary.json").write_text(json.dumps(spark, indent=2))
    print("peak CSS mean by year:", css_peak.groupby(css_peak.index.year).mean().round(1).to_dict())
    print("base CSS mean by year:", css_base.groupby(css_base.index.year).mean().round(1).to_dict())
    print("months peak>0:", out["cssPeakShareMonthsPositive"], "base>0:", out["cssBaseShareMonthsPositive"])
    print("hedge:", {k: v for k, v in hedge.items() if k in ("valueBased", "decomposition", "sensitivity")})
    print("size KB:", round((OUT / "power-fundamentals.json").stat().st_size / 1024, 1), "points:", len(scatter))


if __name__ == "__main__":
    main()
