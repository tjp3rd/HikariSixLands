#!/usr/bin/env python3
# What it does: Generates the comparison tables for the third-platform evaluation from scores.json.
# Used by: Lyra / research team, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import json
d=json.load(open("scores.json")); M=d["M"];W=d["W"];S=d["S"]
names=dict(mau="MAU",aud="Anime/fantasy",fit="16:9",disc="Discovery",eng="Engagement",ai="AI tolerance",link="Link-out",comm="Community",mon="Money",eff="Low effort/API",wren="Wren fit",risk="Risk(5=low)")
order=["fit","aud","ai","eff","wren","comm","disc","link","eng","risk","mau","mon"]
def tot(w,s): return sum(w[m]*v for m,v in zip(M,s))/100
rows=sorted(S.items(),key=lambda kv:-tot(W,kv[1]))
out=[]
hdr="| Rank | Platform | **Weighted** | "+" | ".join(f"{names[m]} (w{W[m]})" for m in order)+" |"
out.append(hdr); out.append("|"+"---|"*(3+len(order)))
for i,(k,s) in enumerate(rows,1):
    sc=dict(zip(M,s))
    out.append(f"| {i} | {k} | **{tot(W,s):.2f}** | "+" | ".join(str(sc[m]) for m in order)+" |")
out.append("")
out.append("### B4. Does the ranking survive different weights?\n")
Weq={m:100/12 for m in M}
Wd=dict(W); Wd.update(disc=20,mau=10,eff=8,wren=6,comm=6)
t=sum(Wd.values()); Wd={k:v*100/t for k,v in Wd.items()}
Wl=dict(W); Wl.update(fit=20,ai=16,aud=10)
t=sum(Wl.values()); Wl={k:v*100/t for k,v in Wl.items()}
def top(w,n=6): 
    r=sorted(S.items(),key=lambda kv:-tot(w,kv[1]))[:n]; return ", ".join(f"{k} {tot(w,v):.2f}" for k,v in r)
out.append("| Weighting | Top 6 |"); out.append("|---|---|")
out.append(f"| Our weights (above) | {top(W)} |")
out.append(f"| Equal weights (all 12 metrics at 8.3%) | {top(Weq)} |")
out.append(f"| Discovery-heavy (discovery 20, scale 10, effort 8, Wren 6, community 6, rest as ours, renormalized) | {top(Wd)} |")
out.append(f"| Format + AI-heavy (16:9 20, AI 16, anime 10, rest as ours, renormalized) | {top(Wl)} |")
out.append("")
out.append("Reading: Discord is #1 in three of the four scenarios and #3 in the discovery-heavy one, where Telegram and Bilibili edge past it. Telegram is always in the top two or three, but its scores lean on thinner evidence (B5). Facebook and Instagram stay in the top 8 mostly on scale and discovery. Bilibili scores well on format and anime but is a Chinese-language-first platform, so I would not treat its score as a recommendation (see B5).")
open("tables.md","w").write("\n".join(out))
print("\n".join(out))
