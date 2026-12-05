#!/usr/bin/env python3
"""Reproduce historical Center 1 CDE and compare 364 vs 365.25 days/year.

Use the original demographic input CSVs (not the count-only feature table).
Preserves notebook case selection, category mapping, population SDs, available
components, and equal month weights. Writes aggregate results only, locally.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

EXPECTED = dict(D0=.123177, D1=.109917, D2=.119432, D3=.117233,
                D4=.127511, D5=.120683, D6=.123088, D7=.129472, D8=.126496)
RACES = ['White', 'Black/African American', 'Other race', 'Asian']
CATEGORIES = [('SEX', 'F'), ('SEX', 'M')] + [('RACE', r) for r in RACES]


def prepare(ehr_path, registry_path, facility):
    e = pd.read_csv(ehr_path)
    e['RACE'] = e['RACE'].replace({
        **dict.fromkeys(['01', '04', '06', '07', 'NI', 'UN', 'OT', 'NS'], 'Other race'),
        '02': 'Asian', '03': 'Black/African American', '05': 'White'})
    # Historical notebook first applied a case-sensitive facility filter.
    e = e.loc[e['FACILITYID'].str.contains(facility, regex=False, na=False)].copy()
    e['ADMIT_DATE'] = pd.to_datetime(e['ADMIT_DATE'])
    e['month'] = e['ADMIT_DATE'].dt.to_period('M').dt.to_timestamp()
    e['age'] = (e['ADMIT_DATE'] - pd.to_datetime(e['BIRTH_DATE'])).dt.days / 364
    m, c, l, p = (e[x] for x in ['MRI-2-ENC', 'CT-2-ENC', 'lip', 'phy'])
    masks = dict(D0=m == m, D1=(m | c) & l, D2=(m | c) & (l | p),
                 D3=m & l, D4=m & (l | p), D5=m | c, D6=m & l & p,
                 D7=m, D8=c & l)
    r = pd.read_csv(registry_path)[['MRN', 'Diagnosis', 'Type', 'Admit Date',
                                   'Age', 'Sex', 'Race']].dropna()
    r['MRN'] = r['MRN'].astype(str)
    r = r.loc[(r['Type'] == 'Ischemic') & (r['Diagnosis'] == 'Primary')].copy()
    parts = r['Admit Date'].str.split(' ').str[0].str.split('/')
    r['year'] = parts.str[2]
    r['mon'] = parts.str[0]
    r['date_order'] = 12 * r['year'].astype(int) + r['mon'].astype(int)
    # Match the original within-MRN sort and first-row selection, including ties.
    cols = [x for x in r.columns if x != 'MRN']
    r = r.groupby('MRN')[cols].apply(lambda g: g.sort_values('date_order').head(1)).dropna().reset_index(drop=True)
    r['month'] = pd.to_datetime(r['year'] + '-' + r['mon'].str.zfill(2)).dt.to_period('M').dt.to_timestamp()
    r['SEX'] = r['Sex'].map({'Female': 'F', 'Male': 'M'})
    r['RACE'] = r['Race'].map({'White': 'White', 'Asian': 'Asian',
        'Black or African American': 'Black/African American',
        'African American': 'Black/African American'}).fillna('Other race')
    r['age'] = r['Age'].astype(str).str.replace(r'[^0-9.]', '', regex=True).str.replace(r'\.(?=.*\.)', '', regex=True).astype(float)
    return e, r, masks


def aggregate(df):
    rows = []
    for month, g in df.groupby('month', observed=True):
        row = {'month': month, 'age_mean': g['age'].mean(), 'age_sd': g['age'].std(ddof=0)}
        row.update({f'{col}:{value}': (g[col] == value).sum() / len(g)
                    for col, value in CATEGORIES})
        rows.append(row)
    return pd.DataFrame(rows, columns=['month', 'age_mean', 'age_sd'] +
                        [f'{c}:{v}' for c, v in CATEGORIES]).set_index('month')


def monthly_cde(e, r, scale):
    e = e.reindex(r.index)
    cols = [f'{c}:{v}' for c, v in CATEGORIES]
    pe, pr = e[cols], r[cols]
    with np.errstate(divide='ignore', invalid='ignore'):
        categorical = (pe - pr).abs() / np.sqrt((pe * (1-pe) + pr * (1-pr))/2)
        age = (e.age_mean * scale - r.age_mean).abs() / np.sqrt(((e.age_sd * scale)**2 + r.age_sd**2)/2)
    # Match the notebook's NaN omission, but fail on infinite components.
    components = pd.concat([categorical, age.rename('age')], axis=1)
    if np.isinf(components.to_numpy(dtype=float)).any():
        raise ValueError('Infinite standardized difference: inspect zero-variance groups locally.')
    return components.mean(axis=1, skipna=True)


def compare(ehr_path, registry_path, facility):
    e, r, masks = prepare(ehr_path, registry_path, facility)
    reg = aggregate(r)
    monthly, summaries = [], []
    for d, mask in masks.items():
        a = aggregate(e.loc[mask])
        old = monthly_cde(a, reg, 1.0)
        new = monthly_cde(a, reg, 364 / 365.25)
        if not old.notna().equals(new.notna()):
            raise ValueError(f'{d}: contributing months changed.')
        monthly.append(pd.DataFrame({'definition': d, 'cde_364': old,
                                     'cde_365_25': new, 'difference': new-old}))
        summaries.append(dict(definition=d, months_364=old.count(), months_365_25=new.count(),
            mean_364=old.mean(), mean_365_25=new.mean(), mean_difference=new.mean()-old.mean(),
            median_364=old.median(), median_365_25=new.median(),
            maximum_364=old.max(), maximum_365_25=new.max(),
            max_month_364=old.idxmax() if old.notna().any() else pd.NaT,
            max_month_365_25=new.idxmax() if new.notna().any() else pd.NaT))
    result = pd.DataFrame(summaries).set_index('definition')
    for suffix in ['364', '365_25']:
        result['rank_' + suffix] = result['mean_' + suffix].rank(method='min')
    return result, pd.concat(monthly).reset_index()


def validate_baseline(result):
    means = pd.Series(EXPECTED).reindex(result.index)
    months = pd.Series({d: 68 if d == 'D6' else 85 for d in EXPECTED}).reindex(result.index)
    if (set(result.index) != set(EXPECTED) or
            not np.allclose(result.mean_364, means, atol=0.00000051, rtol=0) or
            not result.months_364.eq(months).all()):
        raise SystemExit('Baseline does not reproduce the saved notebook means/month counts. Check original input snapshots; do not interpret sensitivity.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--ehr', required=True, type=Path)
    p.add_argument('--registry', required=True, type=Path)
    p.add_argument('--facility-contains', required=True)
    p.add_argument('--out', required=True, type=Path)
    p.add_argument('--monthly-out', required=True, type=Path)
    a = p.parse_args()
    paths = [a.ehr, a.registry, a.out, a.monthly_out]
    if len({x.resolve() for x in paths}) != 4:
        p.error('Input and output paths must all be distinct.')
    for path in paths[:2]:
        if not path.is_file():
            p.error(f'Input file not found: {path}')
    result, monthly = compare(a.ehr, a.registry, a.facility_contains)
    validate_baseline(result)
    for path in paths[2:]:
        path.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(a.out)
    monthly.to_csv(a.monthly_out, index=False)
    print('Baseline reproduced all nine notebook means and contributing-month counts.')
    print(result[['mean_364', 'mean_365_25', 'mean_difference', 'rank_364', 'rank_365_25']].to_string(float_format=lambda x: f'{x:.6f}'))
    print(f'Aggregate outputs: {a.out}, {a.monthly_out}')


if __name__ == '__main__':
    main()
