"""Offseason fit of VC Scout component-level translations from existing MiLB totals only.

For use during season Y+1, fit through the last completed season Y, then replace
the references daily using prospects.scout_stints.with_season_references.
"""
import argparse
import csv
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from itertools import product
from pathlib import Path
import sys
import tempfile

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prospects.scout_stints import (COMPONENTS, EVENT_KEYS, LEVELS, VOLUME, build_references, lookup_reference,
                                   reference_position_eligible, require)


SPORTS = {14:"A", 13:"A+", 12:"AA", 11:"AAA"}
MIN_FIT_SAMPLE = {"hitter":100, "pitcher":120}


def normalize_split(item, role, year, sport):
    """Convert a standalone Stats API player-level season total to ValuCast event names."""
    require(int(item["season"])==year and item["sport"]["id"]==sport, "source season or sport mismatch")
    position=(item.get("position") or {}).get("abbreviation")
    s=item["stat"]
    def opaque_count(key):
        val=s.get(key)
        if role=="pitcher" and key=="gamesPlayed" and val is None:
            val=s.get("gamesPitched")
        require(isinstance(val,int) and not isinstance(val,bool) and val>=0, f"missing or invalid {key}")
        return val
    counts={k:opaque_count(source) for k,source in EVENT_KEYS[role].items()}
    if counts[VOLUME[role]]==0:
        return None
    if role=="pitcher":
        whole,_,part=str(s["inningsPitched"]).partition(".")
        require(whole.isdigit() and part in ("","0","1","2"), "invalid baseball IP")
        counts["pitching_outs"]=int(whole)*3+int(part or "0")
        counts["innings_pitched"]=counts["pitching_outs"]/3
    league=item.get("league") or {}
    team=item.get("team") or {}
    return dict(mlbam_id=int(item["player"]["id"]),role=role,sample_season=year,level=SPORTS[sport],
                league_id=league.get("id") if item.get("numTeams")==1 and team.get("id") else None,
                team_id=team.get("id"),team=team.get("name"),num_teams=item.get("numTeams"),
                age=s.get("age"),position=position,source_position=position,**counts)


def historical_rates(rate_rows, role, exclude_ids, refs):
    """Pair within player across *consecutive* years. A skipped calendar year breaks a pair."""
    volume=VOLUME[role]
    components=COMPONENTS[role]
    by_player=defaultdict(lambda:defaultdict(list))
    for row in rate_rows:
        n=row[volume];pid=row["mlbam_id"];season=row["sample_season"]
        if pid in exclude_ids or n<MIN_FIT_SAMPLE[role] or row["age"] is None:
            continue
        ref,_=lookup_reference(refs[season],row)
        rel=tuple(row[k]/n-ref[k]/ref[volume] for k in components)
        by_player[pid][season].append((row["level"],int(row["age"]),n,rel))
    pairs=[]
    for pid,seasons in by_player.items():
        for year,starts in seasons.items():
            for a,b in product(starts,seasons.get(year+1,())):
                pairs.append((pid,year+1,a,b))
    return pairs


def fit_role(pairs, through, role):
    eligible=[p for p in pairs if p[1]<=through]
    require(eligible, f"no completed {role} transitions by {through}")
    pids,years,starts,ends=zip(*eligible)
    r1=np.asarray([r[3] for r in starts]);r2=np.asarray([r[3] for r in ends])
    weights=np.sqrt([min(a[2],b[2]) for a,b in zip(starts,ends)])
    src, dst = np.asarray([r[0] for r in starts]),np.asarray([r[0] for r in ends])
    age=np.clip([r[1] for r in starts],19,28)
    levels=LEVELS[:-1]
    # Triple-A is the level reference, 23 is the age reference. An unobserved
    # age column adds no information and is omitted rather than inventing a coefficient.
    common=np.column_stack([np.ones(len(starts))]+
        [(src==level).astype(float)-(dst==level) for level in levels]+
        [(age==a) for a in range(19,29) if a!=23 and (age==a).any()])
    factors={}
    for idx,stat in enumerate(COMPONENTS[role]):
        x=r1[:,idx];out={}
        for name,design,y in (
            ("plain",common,r2[:,idx]-x),
            ("controlled",np.column_stack([common,x,x**2]+[x*(src==level) for level in levels]),r2[:,idx])):
            coef,_,rank,_=np.linalg.lstsq(design*weights[:,None],y*weights,rcond=None)
            require(rank==design.shape[1], f"unidentified {role} {stat} {name} factors through {through}")
            out[name]=dict(zip(levels,coef[1:4]))
        factors[stat]={l:[float(out["controlled"].get(l,0)),float(out["plain"].get(l,0))] for l in LEVELS}
    return dict(factors=factors,pairs=len(eligible),identities=len(set(pids)),first_pair_end=min(years),last_pair_end=max(years))


def build_parameters(raw_dir, years, exclude_ids=(), *, first_year=2005, facts_ids=None, facts_years=None, roles=("hitter","pitcher")):
    """Return the annual tables and independent factual rows, without reading career records."""
    years=sorted(set(years)); excluded=set(exclude_ids); facts=defaultdict(list)
    require(years and 2005<=first_year<years[0] and not 2020 in years, "invalid fit years")
    if facts_years is None:
        facts_years=set(years)
    require(max(facts_years,default=first_year)<=max(years),"facts cannot postdate fit run")
    annual={str(y):dict(fit_through=y,reference_season=y,roles={}) for y in years}
    source_pins={}
    for role in roles:
        require(role in COMPONENTS, "unsupported role")
        all_rows=[];refs={}
        for year in range(first_year,max(years)+1):
            if year==2020:
                continue
            yr=[]
            for sport in SPORTS:
                kind="hitting" if role=="hitter" else "pitching"
                path=Path(raw_dir)/f"{year}_{sport}_{kind}.json"
                raw=path.read_bytes();source_pins[path.name]=hashlib.sha256(raw).hexdigest()
                seen=set()
                for item in json.loads(raw):
                    row=normalize_split(item,role,year,sport)
                    if row is None:
                        continue
                    pid=row["mlbam_id"]
                    require(pid not in seen,f"duplicate level aggregate {pid} ({path.name})")
                    seen.add(pid)
                    yr.append(row)
                    if year in facts_years and (facts_ids is None or pid in facts_ids):
                        facts[pid,role,year].append(row)
            refs[year]=build_references(yr,role,exclude_ids=excluded)
            all_rows.extend(r for r in yr if r[VOLUME[role]]>=MIN_FIT_SAMPLE[role] and
                            r["mlbam_id"] not in excluded and reference_position_eligible(r,role))
        pairs=historical_rates(all_rows,role,excluded,refs)
        for year in years:
            conf=fit_role(pairs,year,role)
            conf["references"]=refs[year]
            annual[str(year)]["roles"][role]=conf
    table=dict(schema_version=1,annual=annual,excluded_reference_ids=len(excluded),
               excluded_reference_ids_sha256=hashlib.sha256(",".join(map(str,sorted(excluded))).encode()).hexdigest(),
               sources=source_pins)
    return table,[dict(mlbam_id=k[0],role=k[1],season=k[2],stints=v) for k,v in sorted(facts.items())]


def id_file(path):
    if not path:
        return None
    with path.open(encoding="utf-8-sig",newline="") as src:
        lines=[s.strip() for s in src if s.strip()]
    if lines and "mlbam_id" in next(csv.reader([lines[0]])):
        return {int(r["mlbam_id"]) for r in csv.DictReader(lines)}
    return {int(s) for s in lines}


def dump(path, body):
    path.parent.mkdir(parents=True,exist_ok=True)
    # Write beside the destination and publish only a completed artifact.
    require(not path.exists(),f"output exists: {path}")
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        part=Path(temp)/"stage"
        raw=json.dumps(body,separators=(",",":"),sort_keys=True,allow_nan=False).encode()+b"\n"
        part.write_bytes(gzip.compress(raw,mtime=0) if path.suffix==".gz" else raw)
        part.rename(path)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--raw-dir",type=Path,required=True)
    p.add_argument("--through",type=int,required=True)
    p.add_argument("--years",type=int,nargs="+",help="Dated parameter tables to emit; defaults to --through")
    p.add_argument("--roles",nargs="+",choices=("hitter","pitcher"),default=("hitter","pitcher"))
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--exclude-ids",type=Path)
    p.add_argument("--facts-ids",type=Path)
    p.add_argument("--wanted-triples",type=Path,help="JSON array of [MLBAM ID, role, season] to keep in the fact artifact")
    p.add_argument("--facts-years",type=int,nargs="+")
    p.add_argument("--facts-output",type=Path)
    p.add_argument("--records-path",help="Repository-relative fact artifact location stored in annual parameter wrapper")
    p.add_argument("--hitter-setting",type=float,choices=(0,.5,1))
    p.add_argument("--pitcher-setting",type=float,choices=(0,.5,1))
    p.add_argument("--active-roles",nargs="+",choices=("hitter","pitcher"),
                   help="Publish settings only for these roles; retain both development selections")
    args=p.parse_args()
    years=args.years or [args.through]
    require(max(years)<=args.through,"future year requested")
    require(not args.output.exists() and (not args.facts_output or not args.facts_output.exists()),
            "refusing to overwrite a fitted table or fact file")
    triples=set()
    fact_ids=id_file(args.facts_ids)
    fact_years=args.facts_years if args.facts_output else ()
    if args.wanted_triples:
        require(args.facts_output and not args.facts_ids and not args.facts_years,"use one fact roster")
        triples={(int(pid),role,int(year)) for pid,role,year in json.loads(args.wanted_triples.read_bytes())}
        require(triples and all(pid>0 and role in COMPONENTS and 2005<=y<=args.through for pid,role,y in triples),"invalid fact key")
        fact_ids={x[0] for x in triples};fact_years={x[2] for x in triples}
    params,rows=build_parameters(args.raw_dir,years,id_file(args.exclude_ids) or (),facts_ids=fact_ids,
                                 facts_years=fact_years,roles=args.roles)
    if triples:
        rows=[r for r in rows if (r["mlbam_id"],r["role"],r["season"]) in triples]
        found={(r["mlbam_id"],r["role"],r["season"]) for r in rows}
        params["fact_coverage"]={"requested":len(triples),"available":len(found),
                                 "lacking_positive_supported_stints":[list(k) for k in sorted(triples-found)]}
    if args.records_path:
        params["records_path"]=args.records_path
    require((args.hitter_setting is None)==(args.pitcher_setting is None),"supply both locked settings")
    if args.hitter_setting is not None:
        selections={"hitter":args.hitter_setting,"pitcher":args.pitcher_setting}
        active=args.active_roles or tuple(selections)
        require(set(active)<=set(args.roles),"active role must have a fitted table")
        params["development_settings"]=selections
        params["settings"]={r:selections[r] for r in active}
    else:
        require(not args.active_roles,"select the settings before activating any role")
    params["refit_policy"]="once after each completed minor-league regular season; reuse offsets next season with contemporaneous references"
    params["reference_policy"]="single-club attributable league, otherwise the level-year total; total walks; four supported MiLB levels"
    params["builder_sha256"]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    params["translation_sha256"]=hashlib.sha256((Path(__file__).resolve().parents[1]/"prospects"/"scout_stints.py").read_bytes()).hexdigest()
    if args.facts_output:
        dump(args.facts_output,{"schema_version":1,"records":rows})
        params["records_sha256"]=hashlib.sha256(args.facts_output.read_bytes()).hexdigest()
    dump(args.output,params)
    print(json.dumps({y:{k:(v["pairs"],v["identities"]) for k,v in t["roles"].items()} for y,t in params["annual"].items()}))
