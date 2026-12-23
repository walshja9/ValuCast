"""Display-only recomputation from matching single-level records, before rounding."""
from dataclasses import is_dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from copy import copy


def rate(num, den, places):
    return float((Decimal(num) / Decimal(den)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def corrected(line, parts, pitching):
    """Keep the published sample. Never join on name or change the role or season."""
    if not line or not parts:
        return line
    def count(field):
        values = [r.get(field) for r in parts]
        if any(type(v) is not int or v < 0 for v in values):
            raise ValueError(field)
        return sum(values)
    try:
        k, bb = count('strikeouts'), count('walks')
        if pitching:
            bf = count('batters_faced')
            if not bf or k + bb > bf:
                return line
            if any(line.get(f) not in (None, v) for f,v in [('batters_faced',bf),('strikeouts',k),('walks',bb)]):
                return line
            # Raw level IP is true decimal innings rounded to tenths, not baseball notation.
            innings = [float(r['innings_pitched']) for r in parts]
            if any(v < 0 or abs(v * 3 - round(v * 3)) > .101 for v in innings):
                return line
            outs = sum(round(v * 3) for v in innings)
            if not outs or abs(float(line['ip'])-outs/3) > .051 * len(parts):
                return line
            fixed = dict(k_per_9=rate(k*27, outs, 2), bb_per_9=rate(bb*27, outs, 2),
                         k_bb_pct=rate(100*(k-bb), bf, 1), era=rate(27*count('earned_runs'), outs, 2),
                         whip=rate((bb+count('hits'))*3, outs, 2), ip=outs/3,
                         innings_pitched=outs/3, sample=outs/3)
        else:
            pa, ab, h = count('plate_appearances'), count('at_bats'), count('hits')
            if not pa or k+bb > pa or line.get('pa') != pa or h > ab or ab > pa:
                return line
            extra = count('doubles')+2*count('triples')+3*count('home_runs')
            fixed = dict(k_pct=rate(100*k,pa,1),bb_pct=rate(100*bb,pa,1))
            if ab:
                fixed.update(avg=rate(h,ab,3),slg=rate(h+extra,ab,3),iso=rate(extra,ab,3))
                if all('hit_by_pitch' in r for r in parts):
                    free=bb+count('hit_by_pitch')
                    den=ab+free+count('sac_flies')
                    fixed.update(obp=rate(h+free,den,3),ops=rate((h+free)*ab+(h+extra)*den,den*ab,3))
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return line
    return {**line, **{k:v for k,v in fixed.items() if k in line}}


def display_row(row, index):
    if not getattr(row,'is_prospect',False) or getattr(row, 'role', None) not in ('pitcher','hitter'):
        return row
    group=index.get((str(row.mlbam_id),row.role))
    if not group:
        return row
    season,levels=group
    changes={}
    for attr in ('combined_season_stat_line','stat_line','best_single_level_stat_line'):
        line=getattr(row,attr,None)
        if not line:
            continue
        ctx=row.context or {}
        if str(line.get('season') or ctx.get('stat_line_sample_season'))!=str(season):
            continue
        if attr=='stat_line' and ctx.get('stat_line_source_kind') not in ('current_season',None):
            continue
        keys=line.get('levels') or [line.get('level') or ctx.get('stat_line_level')]
        if len(set(keys))!=len(keys) or not all(levels.get(k) for k in keys):
            continue
        fixed=corrected(line,[levels[k] for k in keys],row.role=='pitcher')
        if fixed!=line:
            changes[attr]=fixed
    if not changes:
        return row
    if is_dataclass(row):
        return replace(row,**changes)
    result=copy(row)
    for key,value in changes.items():
        setattr(result,key,value)
    return result


def build_index(data, supplemental=None):
    index={}
    for key,role in [('hitters','hitter'),('pitchers','pitcher')]:
        for r in (data or {}).get(key,[]):
            pid=str(r.get('mlbam_id'))
            level=r.get('level')
            if not level or pid=='None' or r.get('role')!=role:
                continue
            group=index.setdefault((pid,role),(data['season'],{}))[1]
            if level in group:
                group[level]=None
                continue
            games=(supplemental or {}).get(pid+'_H',{}).get(level) if role=='hitter' else None
            if games and all(games.get(k)==r.get(f) for k,f in [('pa','plate_appearances'),('ab','at_bats'),('h','hits'),('sf','sac_flies'),('bb','walks'),('k','strikeouts')]):
                r={**r,'hit_by_pitch':games['hbp']}
            group[level]=r
    return index
