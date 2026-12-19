"""Preserve intentional edge placement. Recover only a completely lost window."""
def fit_window(x, y, scale, areas, *, recover=False):
    w, h = round(360 * scale), round(520 * scale)
    def rank(area):
        ax, ay, aw, ah = area
        overlap = max(0, min(x+w, ax+aw) - max(x, ax)) * max(0, min(y+h, ay+ah) - max(y, ay))
        cx, cy = x+w/2, y+h/2
        dx, dy = max(ax-cx, 0, cx-ax-aw), max(ay-cy, 0, cy-ay-ah)
        return overlap, -(dx*dx + dy*dy)
    ax, ay, aw, ah = max(areas, key=rank)
    fit = min(1, aw/w, ah/h)
    w, h = max(1, round(w*fit)), max(1, round(h*fit))
    if not recover and any(x < sx+sw and sx < x+w and y < sy+sh and sy < y+h for sx,sy,sw,sh in areas):
        return x, y, w, h
    return min(max(ax, x), ax+aw-w), min(max(ay, y), ay+ah-h), w, h
