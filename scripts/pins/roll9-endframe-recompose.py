#!/usr/bin/env python3
# What it does: SIFT-aligns the end frame to the 11 s frame and recomposes a clean background plate.
# Used by: Selene, 2026-12-04
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
import cv2, numpy as np
G="bot-army/generator-runs/"
E=cv2.resize(cv2.imread(G+"2026-12-04-roll8-endframe-15.0s-braid-fixed.png"),(1280,720))
R=cv2.resize(cv2.imread(G+"2026-12-04-roll6c-start-frame-11.0s.png"),(1280,720))
mE=cv2.resize(cv2.imread("end_mask.png",0),(1280,720)).astype(np.float32)/255
mR=cv2.resize(cv2.imread("r11_mask.png",0),(1280,720)).astype(np.float32)/255
# figure transform from body features (bodies only, heads excluded)
m=np.zeros((720,1280),np.uint8); m[250:720,150:860]=255
sift=cv2.SIFT_create(5000)
k1,d1=sift.detectAndCompute(cv2.cvtColor(E,cv2.COLOR_BGR2GRAY),m)
k2,d2=sift.detectAndCompute(cv2.cvtColor(R,cv2.COLOR_BGR2GRAY),m)
good=[a for a,b in cv2.BFMatcher().knnMatch(d1,d2,k=2) if a.distance<0.7*b.distance]
p1=np.float32([k1[a.queryIdx].pt for a in good]); p2=np.float32([k2[a.trainIdx].pt for a in good])
M,inl=cv2.estimateAffinePartial2D(p1,p2,method=cv2.RANSAC,ransacReprojThreshold=3.0)
print("fig M scale %.4f tx %.1f ty %.1f rot %.2f inl %d"%(np.hypot(M[0,0],M[1,0]),M[0,2],M[1,2],np.degrees(np.arctan2(M[1,0],M[0,0])),inl.sum()))
# drop rotation: keep pure scale+translate for a clean camera-like move
s=np.hypot(M[0,0],M[1,0]); M2=np.float32([[s,0,M[0,2]],[0,s,M[1,2]]])
Ew=cv2.warpAffine(E,M2,(1280,720),flags=cv2.INTER_LANCZOS4,borderMode=cv2.BORDER_REPLICATE)
mEw=cv2.warpAffine(mE,M2,(1280,720),flags=cv2.INTER_LINEAR)
# background plate: end background where end is background, else 11.0 frame where 11.0 is background, else inpaint
Mb=np.load("M_end.npy")  # maps E -> R background
Rb=cv2.warpAffine(R,cv2.invertAffineTransform(Mb),(1280,720),flags=cv2.INTER_LANCZOS4,borderMode=cv2.BORDER_REPLICATE)
mRb=cv2.warpAffine(mR,cv2.invertAffineTransform(Mb),(1280,720))
plate=E.copy().astype(np.float32)
hole=(mE>0.3)
use_R=hole&(mRb<0.3)
plate[use_R]=Rb[use_R]
rest=(hole&~use_R).astype(np.uint8)*255
plate=cv2.inpaint(plate.astype(np.uint8),cv2.dilate(rest,np.ones((5,5),np.uint8)),7,cv2.INPAINT_TELEA).astype(np.float32)
a=cv2.GaussianBlur(np.clip(mEw*1.15,0,1),(5,5),0)[...,None]
yb=int(720*s+M2[1,2])-2; y0=500
def stretch(img):
    img=img.copy(); band=img[y0:yb]
    img[y0:720]=cv2.resize(band,(1280,720-y0),interpolation=cv2.INTER_CUBIC) if band.ndim==3 or True else band
    return img
Ew=stretch(Ew); mEw=stretch(mEw)
a=cv2.GaussianBlur(np.clip(mEw*1.15,0,1),(5,5),0)[...,None]
out=(Ew*a+plate*(1-a))
out=out.astype(np.uint8)
cv2.imwrite(G+"2026-12-04-roll9-endframe-15.0s-recomposed.png",out)
cv2.imwrite("rest_hole.png",rest)
print("inpainted px",int((rest>0).sum()), "uncovered by warped fig", int(((rest>0)&(mEw<0.5)).sum()))
