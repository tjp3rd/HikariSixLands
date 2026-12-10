#!/usr/bin/env python3
# What it does: Scores candidate social platforms against weighted criteria.
# Used by: Lyra / research team, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import json
M=["mau","aud","fit","disc","eng","ai","link","comm","mon","eff","wren","risk"]
W=dict(mau=4,aud=12,fit=14,disc=8,eng=5,ai=12,link=7,comm=9,mon=2,eff=12,wren=10,risk=5)
assert sum(W.values())==100
S={
"Discord":[4,4,4,1,3,4,4,5,3,4,5,3],
"Reddit":[4,4,5,3,3,3,2,5,1,2,2,2],
"Bluesky":[2,2,4,3,3,3,3,3,1,5,4,3],
"Telegram":[5,4,4,2,3,4,4,4,2,5,4,2],
"Tumblr":[3,4,4,3,3,3,4,4,1,3,2,3],
"Facebook":[4,3,5,2,2,4,3,4,3,4,3,3],
"Instagram":[5,4,2,4,3,4,2,3,3,3,3,3],
"TikTok":[5,5,1,5,4,3,2,3,3,2,2,3],
"Threads (paused)":[4,3,2,4,3,3,1,3,1,3,3,3],
"Pinterest":[5,3,2,4,3,2,5,1,2,3,1,3],
"DeviantArt":[3,4,2,3,3,4,3,4,3,2,2,3],
"Bilibili":[4,5,5,3,3,4,2,5,3,2,1,2],
"Dailymotion":[3,2,5,2,2,3,3,1,3,3,1,3],
"Ko-fi":[2,2,4,1,2,4,4,2,4,3,2,4],
"Patreon":[2,2,4,1,3,3,3,4,5,3,2,3],
"Fandom (wiki)":[4,4,3,3,2,3,3,3,2,2,2,3],
"Twitch":[4,2,3,1,3,3,3,4,4,1,3,3],
"Vimeo":[2,1,5,1,2,4,2,1,3,4,1,3],
"Snapchat":[5,2,1,3,3,1,2,2,3,2,1,3],
"Webtoon":[4,4,1,3,3,3,2,4,3,2,2,3],
"Wattpad / Royal Road":[3,4,1,3,3,2,2,4,3,2,2,3],
"pixiv":[3,5,1,3,3,3,2,3,3,2,1,3],
"Niconico":[2,4,4,2,3,3,2,4,3,1,1,3],
"Kick":[3,1,3,2,3,3,3,3,4,1,3,2],
"LinkedIn":[4,1,3,3,4,3,3,2,1,2,1,3],
"AniList / MyAnimeList":[2,5,1,2,3,2,1,3,1,1,1,3],
"Newgrounds":[2,3,3,2,3,1,2,3,2,2,1,3],
"Moltbook (agent network)":[1,1,1,2,1,5,1,2,1,4,4,1],
}
def tot(w,s): return sum(w[m]*v for m,v in zip(M,s))/100
rows=[(k,tot(W,v)) for k,v in S.items()]
rows.sort(key=lambda x:-x[1])
Weq={m:100/12 for m in M}
Wdisc=dict(W); Wdisc['disc']=20; Wdisc['mau']=10; Wdisc['eff']=8; Wdisc['wren']=6; Wdisc['comm']=6; Wdisc['risk']=5
# renormalize
for n,w in [("equal",Weq),("discovery-heavy",Wdisc)]:
    t=sum(w.values()); w={k:v*100/t for k,v in w.items()}
    r=sorted(((k,tot(w,v)) for k,v in S.items()),key=lambda x:-x[1])
    print(n,[(k,round(x,2)) for k,x in r[:8]])
for i,(k,x) in enumerate(rows,1): print(i,k,round(x,2))
json.dump(dict(M=M,W=W,S=S),open("scores.json","w"))
