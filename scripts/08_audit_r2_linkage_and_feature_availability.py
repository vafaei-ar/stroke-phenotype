#!/usr/bin/env python
"""R2 feasibility audit, not a new validated phenotype analysis.

Run on the protected local Center 1 data. Only aggregate counts are printed.
The feature screens are deliberately limited to the historical index encounter;
no inference of clinical absence from missing codes is warranted.

Code-screen sources:
CT perfusion (0042T before 2026): CMS article A58218.
Reperfusion procedure candidates: PMID 33177162 (ICD-9/10/CPT);
code 61645 is an additional CPT screening candidate.
PCORnet CDM v6.1, DIAGNOSIS.DX_SOURCE: DI=discharge, FI=final.
A primary diagnosis (PDX=P) is not necessarily a discharge diagnosis.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from stroke_phenotype.codes import ISCHEMIC_STROKE_ICD9, ISCHEMIC_STROKE_ICD10
from stroke_phenotype.cohort import select_first_qualifying_encounter
from stroke_phenotype.definitions import phenotype_masks
from stroke_phenotype.linkage import (
    _resolve_column,
    linked_patient_precision,
    registry_patient_ids_from_fin_crosswalk,
)

START = pd.Timestamp("2018-02-01")
END = pd.Timestamp("2019-02-01")
CTP = {"0042T"}
IVT_PX = {"9910", "3E03317", "3E04317", "37195", "37201", "37202"}
EVT_PX = {"3974", "1753", "1754", "61645"} | {
    "03" + x + "3ZZ" for x in (
        "CG", "CH", "CJ", "CK", "CL", "CM", "CN", "CP", "CQ"
    )
}
THROMBOLYSIS_HISTORY_DX = {"V4588", "Z9282"}


def ident(s):
    return s.astype("string").str.strip()


def norm(s):
    return ident(s).str.upper()


def codes(s):
    return norm(s).str.replace(".", "", regex=False)


def window(s):
    dates = pd.to_datetime(s, errors="coerce")
    return dates.ge(START) & dates.lt(END)


def keys(frame):
    return set(zip(ident(frame["PATID"]), ident(frame["ENCOUNTERID"])))


def load_local(path, required, optional=()):
    schema = set(pq.read_schema(path).names)
    missing = set(required) - schema
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    cols = list(required) + [x for x in optional if x in schema]
    return pd.read_parquet(path, columns=cols)


def report_extensions(ehr, dx, px, pairs, ref_mask, truth_n):
    """Compare a small set of candidate rules on the unchanged linked cohort.

    Require code-system agreement for the additional feature screens. These are
    structured code signals, not adjudicated imaging or treatment indicators.
    Reperfusion codes can miss procedures and can represent other indications.
    """
    if "PX_TYPE" not in px or "DX_TYPE" not in dx or "DX_SOURCE" not in dx:
        print("EXTENSIONS NOT EVALUABLE: PX_TYPE, DX_TYPE and DX_SOURCE are required.")
        return
    px_code, px_type = codes(px["PX"]), norm(px["PX_TYPE"])
    dx_code, dx_type = codes(dx["DX"]), norm(dx["DX_TYPE"])
    def by_px(code_set, type_set):
        return px_code.isin(code_set) & px_type.isin(type_set)
    def by_dx(code_set, type_set):
        return dx_code.isin(code_set) & dx_type.isin(type_set)
    def flag(frame, condition):
        hits = keys(frame.loc[condition.fillna(False)])
        return pd.Series([pair in hits for pair in pairs], index=ehr.index, dtype=bool)

    # Code screening families, not a complete or clinically adjudicated value set.
    ctp = flag(px, by_px(CTP, {"CH"}))
    ivt = flag(px, (
        by_px({"9910"}, {"09", "9"})
        | by_px({"3E03317", "3E04317"}, {"10"})
        | by_px({"37195", "37201", "37202"}, {"CH"})
    ))
    evt = flag(px, (
        by_px({"3974", "1753", "1754"}, {"09", "9"})
        | by_px({c for c in EVT_PX if c.startswith("03")}, {"10"})
        | by_px({"61645"}, {"CH"})
    ))
    history = flag(dx, by_dx({"V4588"}, {"09", "9"}) | by_dx({"Z9282"}, {"10"}))
    stroke_dx = (
        by_dx({c.replace(".", "").upper() for c in ISCHEMIC_STROKE_ICD9}, {"09", "9"})
        | by_dx({c.replace(".", "").upper() for c in ISCHEMIC_STROKE_ICD10}, {"10"})
    )
    discharge = flag(dx, stroke_dx & norm(dx["DX_SOURCE"]).eq("DI"))
    d = phenotype_masks(ehr, include_exploratory=True)
    d1 = d["D1"]
    lipid = ehr["lipid"].fillna(False).astype(bool)
    procedure = ivt | evt
    rules = {
        "D0 (ICD baseline)": d["D0"],
        "D1 (CT/MRI AND lipid)": d1,
        "D3 (MRI AND lipid)": d["D3"],
        "D0 AND discharge ischemic code": discharge,
        "D0 AND CTP code": ctp,
        "D0 AND thrombolytic procedure code": ivt,
        "D0 AND endovascular procedure code": evt,
        "D0 AND thrombolysis history/transfer code": history,
        "D1 OR (CTP AND lipid)": d1 | (ctp & lipid),
        "D1 OR reperfusion procedure code": d1 | procedure,
        "D1 OR reperfusion procedure or history/transfer code": d1 | procedure | history,
        "D1 OR discharge ischemic code": d1 | discharge,
        "D1 AND discharge ischemic code": d1 & discharge,
    }
    rows = []
    for label, mask in rules.items():
        positive = int(mask.sum())
        matched = int((mask & ref_mask).sum())
        added, removed = mask & ~d1, d1 & ~mask
        rows.append({
            "rule": label,
            "positive": positive,
            "registry_matched": matched,
            "PPV_pct": 100 * matched / positive if positive else float("nan"),
            "capture_pct": 100 * matched / truth_n,
            "added_vs_D1": int(added.sum()),
            "added_registry_vs_D1": int((added & ref_mask).sum()),
            "removed_vs_D1": int(removed.sum()),
            "removed_registry_vs_D1": int((removed & ref_mask).sum()),
        })
    print("\nCODE-SYSTEM-CONCORDANT FEATURE EXTENSIONS (exploratory)")
    print("All rules are restricted to the same ICD-positive index patients; no D0-negative patients can be recovered.")
    print("Registry denominator:", truth_n)
    print("Procedure code type counts in index cohort:")
    print(px_type.value_counts(dropna=False).to_string())
    print("Diagnosis code type counts in index cohort:")
    print(dx_type.value_counts(dropna=False).to_string())
    print(pd.DataFrame(rows).to_string(index=False, float_format=lambda x: f"{x:.2f}"))
    print("61645 can represent intracranial thrombectomy and/or thrombolysis; the endovascular flag is not confirmed EVT.")
    print("History/transfer diagnoses are separate from documented index-encounter procedures.")
    print("CPT/ICD procedure codes do not establish treatment indication, completeness or medication receipt.")
    print("No external-center feature results or new primary phenotype definitions are inferred.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ehr", required=True)
    p.add_argument("--registry", required=True)
    p.add_argument("--registry-conversion", required=True)
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--evaluate-extensions", action="store_true", help="Evaluate focused code-system-concordant D1 extensions")
    a = p.parse_args()
    ehr = pd.read_csv(a.ehr, dtype={"patient_id": "string", "encounter_id": "string"})
    ehr = ehr.loc[window(ehr["admit_date"])].copy()
    ehr["admit_date"] = pd.to_datetime(ehr["admit_date"])
    ehr = select_first_qualifying_encounter(ehr, patient_col="patient_id", date_col="admit_date")
    if ehr["patient_id"].isna().any() or ehr["patient_id"].duplicated().any():
        raise ValueError("Expected one nonmissing patient identifier per selected EHR row")
    registry_header = pd.read_csv(a.registry, nrows=0)
    registry_fin_col = _resolve_column(registry_header, "FIN", table="registry")
    registry_date_col = _resolve_column(registry_header, "Admit Date", table="registry")
    registry_type_col = _resolve_column(registry_header, "Type", table="registry")
    registry = pd.read_csv(a.registry, dtype={registry_fin_col: "string"}, low_memory=False)
    registry = registry.rename(columns={
        registry_fin_col: "FIN", registry_date_col: "Admit Date", registry_type_col: "Type",
    })
    registry = registry.loc[window(registry["Admit Date"].astype("string").str.split().str[0]) & norm(registry["Type"]).eq("ISCHEMIC")].copy()
    # Resolve actual header names before loading identifier columns as strings.
    # The historical linkage helper already accepts PATID/PAT ID/PAT_ID aliases.
    conv_header = pd.read_csv(a.registry_conversion, nrows=0)
    conv_fin_col = _resolve_column(conv_header, "FIN", table="conversion")
    conv_patient_col = _resolve_column(conv_header, "PAT_ID", table="conversion")
    conv = pd.read_csv(
        a.registry_conversion,
        usecols=[conv_fin_col, conv_patient_col],
        dtype={conv_fin_col: "string", conv_patient_col: "string"},
        low_memory=False,
    ).rename(columns={conv_fin_col: "FIN", conv_patient_col: "PAT_ID"})
    truth = registry_patient_ids_from_fin_crosswalk(registry, conv)
    truth_set = set(ident(truth))
    # Separate mapping failure from repeated records / repeated patients.
    rfin = ident(registry["FIN"])
    cv = conv.assign(FIN=ident(conv["FIN"]), PAT_ID=ident(conv["PAT_ID"]))
    cv = cv.loc[cv["FIN"].notna() & cv["FIN"].ne("") & cv["PAT_ID"].str.startswith("PSU", na=False)]
    mapped = rfin.notna() & rfin.ne("") & rfin.isin(cv["FIN"])
    ambiguous = cv.groupby("FIN")["PAT_ID"].nunique()
    print("LINKAGE AUDIT")
    print("Registry ischemic rows:", len(registry))
    print("Rows with missing/empty FIN:", int((rfin.isna() | rfin.eq("")).sum()))
    print("Rows with at least one mapped PSU patient:", int(mapped.sum()))
    print("Rows without mapped PSU patient:", int((~mapped).sum()))
    print("Distinct registry FINs with multiple mapped patients:", int(ambiguous[ambiguous.gt(1)].index.isin(rfin).sum()))
    print("Unique linked registry patients:", len(truth_set))
    print("EHR index patients in window:", len(ehr))
    if not truth_set:
        raise ValueError("No linked registry patients")
    out = linked_patient_precision(ehr, truth, include_exploratory=True)
    out["missed_linked_registry"] = len(truth_set) - out["matched_registry"]
    out["linked_registry_capture_pct"] = 100 * out["matched_registry"] / len(truth_set)
    print(out.to_string(index=False))
    checkpoint = pd.read_csv(Path(__file__).resolve().parents[1] / "reference" / "center1_linked_reviewer_expected.csv")
    comparison = out.merge(checkpoint, on="definition", suffixes=("_observed", "_expected"), validate="one_to_one")
    exact = (
        len(registry) == 712 and len(truth_set) == 702 and len(ehr) == 921
        and len(comparison) == len(checkpoint) == len(out) == 10
        and all(comparison[f"{name}_observed"].eq(comparison[f"{name}_expected"]).all()
                for name in ("definition_positive", "matched_registry"))
    )
    print("Exact R1 linked checkpoint match:", exact)
    if not exact:
        print("STOP: reconcile the input cohort and mapping before using new results.")
        return
    print("Capture is conditional on linkage and patient-level membership, not encounter-level sensitivity.")
    print("Full registry eligibility and event concordance are not established by this audit.")

    dx = load_local(a.data_dir / "diagnosis.parquet", ["PATID", "ENCOUNTERID", "DX"], ["DX_SOURCE", "PDX", "DX_TYPE"])
    px = load_local(a.data_dir / "procedures.parquet", ["PATID", "ENCOUNTERID", "PX"], ["PX_TYPE"])
    pairs = list(zip(ident(ehr["patient_id"]), ident(ehr["encounter_id"])))
    # Match historical index encounter, not other visits of the same patient.
    index_keys = set(pairs)
    ref_mask = ident(ehr["patient_id"]).isin(truth_set)
    dx_keys = pd.Series(list(zip(ident(dx["PATID"]), ident(dx["ENCOUNTERID"]))), index=dx.index)
    px_keys = pd.Series(list(zip(ident(px["PATID"]), ident(px["ENCOUNTERID"]))), index=px.index)
    dx = dx.loc[dx_keys.isin(index_keys)].copy()
    px = px.loc[px_keys.isin(index_keys)].copy()
    stroke_codes = {x.replace(".", "").upper() for x in (*ISCHEMIC_STROKE_ICD9, *ISCHEMIC_STROKE_ICD10)}
    ischemic = dx.loc[codes(dx["DX"]).isin(stroke_codes)].copy()
    print("\nFEATURE AVAILABILITY (screening only)")
    print("Index encounters with any diagnosis row:", len(keys(dx)))
    print("Index encounters with any procedure row:", len(keys(px)))
    print("Index encounters with eligible ischemic diagnosis:", len(keys(ischemic)))
    if "DX_SOURCE" in ischemic:
        print("Ischemic diagnosis row counts by DX_SOURCE:")
        print(norm(ischemic["DX_SOURCE"]).value_counts(dropna=False).to_string())
    else:
        print("DX_SOURCE unavailable in diagnosis table")
    if "PDX" in ischemic:
        print("Ischemic diagnosis row counts by PDX:")
        print(norm(ischemic["PDX"]).value_counts(dropna=False).to_string())
    else:
        print("PDX unavailable in diagnosis table")
    screens = {
        "CTP procedure candidate": keys(px.loc[codes(px["PX"]).isin(CTP)]),
        "Thrombolysis procedure candidate": keys(px.loc[codes(px["PX"]).isin(IVT_PX)]),
        "Thrombectomy procedure candidate": keys(px.loc[codes(px["PX"]).isin(EVT_PX)]),
        "Thrombolysis history/transfer diagnosis candidate": keys(dx.loc[codes(dx["DX"]).isin(THROMBOLYSIS_HISTORY_DX)]),
    }
    if "DX_SOURCE" in ischemic:
        screens["Discharge ischemic diagnosis (DI)"] = keys(ischemic.loc[norm(ischemic["DX_SOURCE"]).eq("DI")])
        screens["Discharge or final ischemic diagnosis (DI/FI)"] = keys(ischemic.loc[norm(ischemic["DX_SOURCE"]).isin({"DI","FI"})])
    if "PDX" in ischemic:
        screens["Primary ischemic diagnosis (P; not discharge-specific)"] = keys(ischemic.loc[norm(ischemic["PDX"]).eq("P")])
    for label, hits in screens.items():
        mask = pd.Series([key in hits for key in pairs], index=ehr.index)
        print(f"{label}: index-positive={int(mask.sum())}; registry-matched={int((mask & ref_mask).sum())}")
    print("A zero candidate count does not prove clinical absence or complete coding.")
    print("Treatment indication and medication administration are not verified; candidate code hits require review.")
    print("No new clinical feature definition has been validated; no patient identifiers were printed.")
    if a.evaluate_extensions:
        report_extensions(ehr, dx, px, pairs, ref_mask, len(truth_set))


if __name__ == "__main__":
    main()
