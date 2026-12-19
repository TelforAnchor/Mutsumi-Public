from app.desktop.framing import fit_window


def test_saved_partial_position_is_preserved_unless_no_body_is_reachable():
    assert fit_window(-121, 668, 1.65, [(0,0,1707,1019)]) == (-121,668,594,858)
    assert fit_window(-570, 668, 1.65, [(0,0,1707,1019)], recover=True) == (0,161,594,858)
    assert fit_window(3000, 4000, 1, [(0,0,1707,1019)]) == (1347,499,360,520)


def test_negative_monitor_and_oversized_scale():
    assert fit_window(-1000, 40, 1, [(-1280,0,1280,1000),(0,0,1920,1040)]) == (-1000,40,360,520)
    x,y,w,h=fit_window(-1000,350,2.5,[(-1280,0,1280,800),(0,0,1920,1040)])
    assert -1280<=x<=-w and y==350 and h==800 and w==554
