#!/usr/bin/env python3
# What it does: Alignment/recompose experiments for the roll 9 end frame.
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import cv2, numpy as np, sys
G="bot-army/generator-runs/"
ref=cv2.resize(cv2.imread(G+"2026-12-04-roll6c-start-frame-11.0s.png"),(1280,720))
mov=cv2.resize(cv2.imread(sys.argv[1]),(1280,720))
x0,y0,x1,y1=[int(v) for v in sys.argv[2].split(',')]
m=np.zeros((720,1280),np.uint8); m[y0:y1,x0:x1]=255
sift=cv2.SIFT_create(4000)
k1,d1=sift.detectAndCompute(cv2.cvtColor(mov,cv2.COLOR_BGR2GRAY),m)
k2,d2=sift.detectAndCompute(cv2.cvtColor(ref,cv2.COLOR_BGR2GRAY),None)
ms=cv2.BFMatcher().knnMatch(d1,d2,k=2); good=[a for a,b in ms if a.distance<0.7*b.distance]
p1=np.float32([k1[a.queryIdx].pt for a in good]); p2=np.float32([k2[a.trainIdx].pt for a in good])
M,inl=cv2.estimateAffinePartial2D(p1,p2,method=cv2.RANSAC,ransacReprojThreshold=3.0)
print(sys.argv[2],"good",len(good),"inl",int(inl.sum()),"scale %.4f tx %.1f ty %.1f rot %.2f"%(np.hypot(M[0,0],M[1,0]),M[0,2],M[1,2],np.degrees(np.arctan2(M[1,0],M[0,0]))))
