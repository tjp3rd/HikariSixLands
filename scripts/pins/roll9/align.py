#!/usr/bin/env python3
# What it does: Alignment/recompose experiments for the roll 9 end frame.
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import cv2, numpy as np, sys
G="bot-army/generator-runs/"
ref=cv2.imread(G+"2026-12-04-roll6c-start-frame-11.0s.png"); ref=cv2.resize(ref,(1280,720))
mov=cv2.imread(sys.argv[1]); mov=cv2.resize(mov,(1280,720))
def mask(h=720,w=1280):
    m=np.zeros((h,w),np.uint8)
    m[0:330,900:1280]=255   # moon
    m[430:720,880:1280]=255 # railing + flowers
    m[380:720,0:150]=255    # ocean / pier left
    return m
orb=cv2.SIFT_create(4000)
k1,d1=orb.detectAndCompute(cv2.cvtColor(mov,cv2.COLOR_BGR2GRAY),mask())
k2,d2=orb.detectAndCompute(cv2.cvtColor(ref,cv2.COLOR_BGR2GRAY),mask())
bf=cv2.BFMatcher(); ms=bf.knnMatch(d1,d2,k=2)
good=[m for m,n in ms if m.distance<0.7*n.distance]
p1=np.float32([k1[m.queryIdx].pt for m in good]); p2=np.float32([k2[m.trainIdx].pt for m in good])
M,inl=cv2.estimateAffinePartial2D(p1,p2,method=cv2.RANSAC,ransacReprojThreshold=2.0)
s=np.hypot(M[0,0],M[1,0]); print("matches",len(good),"inliers",int(inl.sum()),"scale",s,"tx",M[0,2],"ty",M[1,2],"rot",np.degrees(np.arctan2(M[1,0],M[0,0])))
np.save(sys.argv[2],M)
