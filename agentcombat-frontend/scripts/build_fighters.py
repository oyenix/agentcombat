"""Cut the fighter sheet into jointed puppets the fight screen can animate.

    pip install opencv-python-headless pillow numpy
    python scripts/build_fighters.py

Reads  scripts/fighters-sheet.webp (4 x 3 full-body robots)
Writes public/fighters/<id>.webp   (the body parts, packed)
       public/avatars/<id>.webp    (shop / roster card)
       lib/fighter-rigs.json       (where each part is and where it bends)

RIGS holds hand-placed joints in cell pixels. "near" is the arm and leg on
the viewer's left, drawn in front of the body; "far" is the other side.
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
UP = 2          # the sheet is small, so parts are enlarged once, smoothly
XS = [(12, 392), (390, 768), (768, 1146), (1146, 1536)]
YS = [(8, 332), (332, 664), (664, 1002)]
ORDER = ["voltex", "titan", "zenith", "nexus", "rageon", "nyx",
         "seraph", "orion", "kensei", "frostblade", "toxin", "vixen"]

# near/far arm: shoulder, elbow, wrist, knuckles | near/far leg: hip, knee, ankle, toe
# w: body width multiplier | pad: near shoulder armour (x, y, rx, ry)
# back: cape/wing/tube areas behind the body | hold_*: weapons that move with a hand
RIGS = {
 "voltex": dict(cape=True, neck=(236,58), head=(243,34), hip=(243,150), w=1.0, pad=(200,76,27,26),
   near_arm=[(198,84),(178,110),(163,162),(167,186)], far_arm=[(268,86),(278,124),(300,166),(306,186)],
   near_leg=[(222,160),(198,220),(162,284),(152,308)], far_leg=[(258,165),(278,228),(276,284),(296,310)],
   back=[[(78,30),(130,28),(205,50),(190,86),(125,150),(60,196),(46,192),(48,150),(100,100),(80,60)]],
   cut=[[(126,216),(150,186),(176,164),(200,152),(214,164),(186,192)]],
   hold_far=[[(300,186),(316,184),(328,232),(318,226)]]),
 "titan": dict(neck=(186,62), head=(184,38), hip=(208,160), w=1.45, pad=(112,82,42,34),
   near_arm=[(136,96),(104,132),(82,182),(84,214)], far_arm=[(262,96),(276,136),(304,180),(312,208)],
   near_leg=[(168,172),(148,228),(120,286),(108,310)], far_leg=[(240,176),(266,232),(256,286),(276,310)]),
 "zenith": dict(cape=True, neck=(192,58), head=(190,34), hip=(198,150), w=1.0, pad=(130,82,32,30),
   near_arm=[(142,96),(122,122),(112,168),(114,190)], far_arm=[(236,88),(246,130),(262,170),(268,192)],
   near_leg=[(170,162),(152,222),(124,284),(118,308)], far_leg=[(210,170),(230,228),(232,284),(250,308)],
   back=[[(96,120),(140,110),(240,120),(270,150),(352,276),(290,290),(180,290),(110,262),(56,302),(26,268),(60,190)]]),
 "nexus": dict(cape=True, cut=[[(232,80),(262,80),(262,112),(250,122),(238,112)]], neck=(180,70), head=(178,46), hip=(188,156), w=0.95, pad=(134,88,28,20),
   near_arm=[(136,100),(114,126),(106,172),(110,196)], far_arm=[(222,98),(238,136),(268,130),(286,112)],
   near_leg=[(162,168),(146,232),(124,284),(116,308)], far_leg=[(206,172),(222,234),(222,284),(236,308)],
   back=[[(140,150),(240,150),(290,262),(268,292),(196,284),(110,270),(80,296),(62,268),(110,200)]]),
 "rageon": dict(neck=(212,62), head=(212,36), hip=(218,156), w=1.15, pad=(134,76,34,30),
   near_arm=[(142,92),(114,116),(82,166),(76,188)], far_arm=[(262,92),(268,132),(302,178),(314,204)],
   near_leg=[(176,168),(154,226),(122,292),(110,316)], far_leg=[(240,176),(276,236),(278,292),(300,316)],
   back=[[(136,168),(210,200),(204,256),(168,240),(76,266),(38,292),(10,270),(30,238)]],
   crown=[[(180,34),(178,14),(194,0),(202,4),(196,24),(204,34)],[(226,28),(232,20),(228,4),(242,16),(240,36),(230,44)]], back_min=125,
   hold_near=[[(56,130),(66,90),(88,84),(92,116),(74,140)]]),
 "nyx": dict(neck=(198,66), head=(200,42), hip=(210,152), w=0.95, pad=(140,74,28,22),
   near_arm=[(146,88),(112,104),(88,154),(90,176)], far_arm=[(236,96),(252,132),(280,162),(290,178)],
   near_leg=[(172,166),(150,226),(116,290),(104,316)], far_leg=[(224,176),(262,232),(266,290),(290,316)],
   back=[[(140,166),(150,190),(110,266),(96,280),(94,220)]],
   hold_near=[[(30,238),(34,180),(74,122),(78,150),(64,196)],[(66,112),(84,82),(116,84),(112,104)]],
   hold_far=[[(284,116),(316,150),(338,234),(326,232),(294,180)]]),
 "seraph": dict(crown=[[(158,8),(222,8),(222,30),(158,30)]], neck=(194,72), head=(194,46), hip=(202,152), w=0.92, pad=(148,92,24,20),
   near_arm=[(148,102),(134,132),(118,176),(118,198)], far_arm=[(234,104),(244,138),(264,174),(272,194)],
   near_leg=[(172,166),(148,232),(114,292),(106,316)], far_leg=[(232,172),(256,238),(256,294),(282,316)],
   back=[[(48,28),(130,64),(150,110),(130,150),(44,190),(32,136),(34,80)],[(308,30),(332,80),(334,146),(322,190),(250,150),(236,100),(240,70)],[(186,160),(228,160),(232,324),(192,324)]],
   hold_near=[[(74,250),(78,200),(98,158),(108,170),(92,220)]], hold_far=[[(272,196),(282,196),(310,260),(300,250)]]),
 "orion": dict(cape=True, neck=(180,62), head=(180,38), hip=(184,152), w=1.05, pad=(122,78,30,26),
   near_arm=[(118,90),(92,132),(146,136),(166,140)], far_arm=[(224,88),(226,120),(240,156),(252,166)],
   near_leg=[(150,166),(142,226),(120,292),(110,316)], far_leg=[(214,172),(252,232),(256,292),(284,316)],
   back=[[(130,150),(232,160),(284,280),(258,300),(170,300),(80,290),(14,290),(14,264),(80,206)]],
   hold_near=[[(136,88),(150,84),(262,136),(364,192),(360,208),(330,206),(236,162),(222,188),(188,180),(194,146)]]),
 "kensei": dict(neck=(236,58), head=(238,36), hip=(238,152), w=1.15, pad=(168,70,32,28),
   near_arm=[(178,88),(148,108),(124,136),(132,160)], far_arm=[(272,92),(284,130),(312,158),(324,172)],
   near_leg=[(204,168),(172,226),(122,286),(112,316)], far_leg=[(262,172),(290,230),(288,290),(314,316)],
   hold_near=[[(38,184),(38,150),(80,90),(126,70),(130,96),(112,130),(96,190),(56,208),(44,200)]],
   hold_far=[[(298,98),(330,110),(358,184),(352,206),(330,200),(312,180),(318,140)]]),
 "frostblade": dict(neck=(196,68), head=(192,42), hip=(208,154), w=0.95, pad=(140,82,28,24),
   near_arm=[(146,96),(122,120),(112,168),(120,190)], far_arm=[(242,96),(254,136),(282,176),(296,192)],
   near_leg=[(180,170),(150,226),(114,290),(104,316)], far_leg=[(232,176),(258,234),(262,290),(290,316)],
   back=[[(84,50),(120,56),(118,20),(156,60),(140,90),(100,104)],[(168,210),(214,210),(212,276),(188,290),(168,270)],[(240,64),(262,52),(270,90),(264,112),(244,100)]],
   hold_near=[[(48,72),(100,112),(112,130),(104,190),(68,166),(50,128)]], hold_far=[[(286,150),(310,116),(318,160),(308,180),(294,174)]]),
 "toxin": dict(neck=(192,64), head=(192,38), hip=(208,152), w=1.0, pad=(140,76,30,24),
   near_arm=[(140,94),(108,112),(102,164),(106,190)], far_arm=[(238,94),(248,130),(280,168),(292,186)],
   near_leg=[(168,168),(146,222),(114,290),(104,316)], far_leg=[(228,174),(258,224),(256,290),(284,316)],
   back=[[(118,56),(126,26),(160,20),(168,60),(140,70)],[(176,200),(210,200),(206,250),(186,276),(172,250)]],
   hold_near=[[(80,60),(110,56),(122,96),(120,160),(90,166),(88,210),(100,228),(84,232),(36,164),(60,150),(56,110),(82,96)]],
   hold_far=[[(274,118),(296,112),(346,200),(322,210),(290,166)]]),
 "vixen": dict(neck=(194,70), head=(192,44), hip=(204,152), w=0.92, pad=(140,82,28,22),
   near_arm=[(144,94),(122,116),(102,148),(88,168)], far_arm=[(234,94),(244,132),(280,158),(306,162)],
   near_leg=[(172,166),(146,228),(102,290),(88,316)], far_leg=[(224,168),(246,230),(252,290),(272,316)],
   crown=[[(130,24),(150,8),(180,14),(184,50),(160,40),(142,46),(146,58),(130,58)],[(190,14),(214,8),(236,40),(236,60),(224,60),(222,44),(206,40)]],
   back=[[(86,250),(130,196),(200,190),(250,220),(278,262),(230,260),(200,276),(166,290),(150,250)]]),
}
LIMBS = ["near_arm", "far_arm", "near_leg", "far_leg"]
WIDTH = {"arm": (15, 15, 15), "leg": (22, 20, 17)}


def seg_dist(p, a, b):
    """Distance from every pixel to a segment, and how far along it (0..1)."""
    a, b = np.array(a, float), np.array(b, float)
    d = b - a
    t = ((p - a) @ d) / max(1e-6, d @ d)
    return np.linalg.norm(p - (a + np.clip(t, 0, 1)[..., None] * d), axis=-1), t


def poly(shape, pts):
    m = np.zeros(shape, np.uint8)
    for q in pts or []:
        cv2.fillPoly(m, [np.array(q, np.int32)], 1)
    return m.astype(bool)


def build(name, img):
    r, h, w = RIGS[name], *img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    P = np.stack([xx, yy], -1).astype(float)
    k = r["w"]

    # normalised distance to every bone: < 1 is "inside" that body part
    bones = {}
    for limb in LIMBS:
        pts, wid = r[limb], WIDTH[limb[-3:]]
        for i, part in enumerate(("up", "lo", "end")):
            d, _ = seg_dist(P, pts[i], pts[i + 1])
            bones[f"{limb}_{part}"] = d / (wid[i] * k)
    chest = (r["neck"][0], r["neck"][1] + 34)
    d, _ = seg_dist(P, chest, r["hip"])
    bones["torso"] = d / (34 * k)
    ds, _ = seg_dist(P, r["near_arm"][0], r["far_arm"][0])
    bones["torso"] = np.minimum(bones["torso"], ds / (30 * k))
    d, _ = seg_dist(P, r["neck"], r["head"])
    bones["head"] = d / 25.0
    px, py, rx, ry = r["pad"]
    pad = np.hypot((xx - px) / rx, (yy - py) / ry)

    holds = {"near_arm_end": poly((h, w), r.get("hold_near")), "far_arm_end": poly((h, w), r.get("hold_far"))}
    back = poly((h, w), r.get("back"))
    near = np.min(np.stack([*bones.values(), pad]), 0)

    # ---- cut the robot out of its background
    gc = np.full((h, w), cv2.GC_BGD, np.uint8)
    gc[(near < 1.75) | back | holds["near_arm_end"] | holds["far_arm_end"]] = cv2.GC_PR_BGD
    gc[near < 1.1] = cv2.GC_PR_FGD
    lum = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[..., 2]
    props = back | holds["near_arm_end"] | holds["far_arm_end"]
    gc[props & (lum > 95)] = cv2.GC_PR_FGD
    # flat, dark areas beside the body are background, however close they are
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    detail = cv2.GaussianBlur(np.abs(cv2.Laplacian(grey, cv2.CV_32F)), (0, 0), 2.2)
    flat = (detail < 5.5) & (lum < 85)
    gc[flat & (near > 0.8) & ~(back & (r.get("cape", False) | (lum > 38)))] = cv2.GC_BGD
    gc[near < 0.55] = cv2.GC_FGD
    crown = poly((h, w), r.get("crown"))
    gc[crown & (lum > 80)] = cv2.GC_FGD
    gc[back & (lum > r.get("back_min", 256))] = cv2.GC_FGD
    gc[poly((h, w), r.get("cut"))] = cv2.GC_BGD
    # nothing below the soles: that's the glowing floor
    for limb in ("near_leg", "far_leg"):
        toe = r[limb][3]
        gc[int(toe[1] + 8 * k ** 0.5):, max(0, toe[0] - 50):toe[0] + 50] = cv2.GC_BGD
    cv2.grabCut(img, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), 6, cv2.GC_INIT_WITH_MASK)
    fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(fg)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < 60:
            fg[lab == i] = 0
    fg = fg.astype(bool)

    # ---- hand every pixel to one part
    names = [*bones]
    owner = np.array(names, dtype=object)[np.argmin(np.stack([bones[n] for n in names]), 0)]
    owner[(pad < 1) & (bones["head"] > 1)] = "pad"
    # only marked areas are cape; loose edges stay with the limb they sit on
    owner[back & (near > 1.15)] = "back"
    owner[back & (bones["torso"] > 1.3) & (near > 1.0)] = "back"
    for part, m in holds.items():
        limb = part[:-4]
        body = np.minimum(bones[f"{limb}_up"], bones[f"{limb}_lo"])
        owner[m & ((body > 0.95) | (bones[part] < body))] = part

    owner[crown] = "head"

    parts = {}
    joint = {}
    for limb in LIMBS:
        for i, p in enumerate(("up", "lo", "end")):
            joint[f"{limb}_{p}"] = (r[limb][i], r[limb][i + 1])
    joint.update(torso=(r["hip"], r["neck"]), head=(r["neck"], r["head"]),
                 pad=((px, py), (px, py - 10)), back=(r["neck"], r["hip"]))
    big = cv2.resize(img, None, fx=UP, fy=UP, interpolation=cv2.INTER_CUBIC)
    blur = cv2.GaussianBlur(big, (0, 0), 1.6)
    big = cv2.addWeighted(big, 1.5, blur, -0.5, 0)
    for part in ["back", *names, "pad"]:
        m = fg & (owner == part)
        # carry a little of the neighbour past each joint so bends don't open gaps
        limb, _, p = part.rpartition("_")
        if limb in LIMBS:
            wid = WIDTH[limb[-3:]][("up", "lo", "end").index(p)] * k
            a, b = joint[part]
            ends = [np.hypot(xx - a[0], yy - a[1]) < wid * 0.8]
            if p != "end":
                ends.append(np.hypot(xx - b[0], yy - b[1]) < wid * 0.8)
            m |= fg & np.logical_or.reduce(ends) & (owner != "back")
        if part == "torso":
            m |= fg & (owner == "pad") & (bones["torso"] < 1)
        if part not in ("head", "near_arm_end", "far_arm_end"):   # drop stray specks
            _, lab, st, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8))
            area = st[1:, cv2.CC_STAT_AREA]
            if len(area):
                m = np.isin(lab, 1 + np.where(area >= area.max() * 0.08)[0])
        if m.sum() < 12:
            continue
        a = cv2.resize(m.astype(np.float32), None, fx=UP, fy=UP, interpolation=cv2.INTER_CUBIC)
        a = np.clip((cv2.GaussianBlur(a, (0, 0), 1.1) - 0.30) / 0.45, 0, 1)
        ys, xs = np.where(a > 0.02)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        rgba = np.dstack([big[y0:y1, x0:x1], (a[y0:y1, x0:x1] * 255).astype(np.uint8)])
        rgba[rgba[..., 3] == 0] = 0
        parts[part] = (rgba, (int(x0), int(y0)), joint[part])
    return parts, fg


def pack(parts):
    """Simple shelf packing; returns the atlas and each part's rectangle."""
    width, x, y, shelf, place = 1024, 0, 0, 0, {}
    for n, (im, _, _) in sorted(parts.items(), key=lambda kv: -kv[1][0].shape[0]):
        ih, iw = im.shape[:2]
        if x + iw > width:
            x, y, shelf = 0, y + shelf + 2, 0
        place[n] = (x, y)
        x, shelf = x + iw + 2, max(shelf, ih)
    atlas = np.zeros((y + shelf, width, 4), np.uint8)
    for n, (px, py) in place.items():
        im = parts[n][0]
        atlas[py:py + im.shape[0], px:px + im.shape[1]] = im
    return atlas, place


def main():
    sheet = cv2.imread(str(ROOT / "scripts/fighters-sheet.webp"))
    (ROOT / "public/fighters").mkdir(exist_ok=True)
    rigs = {}
    for i, name in enumerate(ORDER):
        (x0, x1), (y0, y1) = XS[i % 4], YS[i // 4]
        cell = sheet[y0:y1, x0:x1]
        parts, _ = build(name, cell)
        atlas, place = pack(parts)
        cv2.imwrite(str(ROOT / f"public/fighters/av_{name}.webp"), atlas, [cv2.IMWRITE_WEBP_QUALITY, 86])
        neck = RIGS[name]["neck"][0]
        cx = int(np.clip(neck, 150, cell.shape[1] - 150))
        card = cv2.resize(cell[8:308, cx - 150:cx + 150], (480, 480), interpolation=cv2.INTER_CUBIC)
        cv2.imwrite(str(ROOT / f"public/avatars/av_{name}.webp"), card, [cv2.IMWRITE_WEBP_QUALITY, 84])
        rigs[f"av_{name}"] = {
            n: {"r": [*place[n], im.shape[1], im.shape[0]], "o": o,
                "a": [c * UP for c in a], "b": [c * UP for c in b]}
            for n, (im, o, (a, b)) in parts.items()}
    (ROOT / "lib/fighter-rigs.json").write_text(json.dumps(rigs, separators=(",", ":")))


if __name__ == "__main__":
    sys.exit(main())
