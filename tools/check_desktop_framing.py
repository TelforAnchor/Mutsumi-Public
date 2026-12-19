"""Interactive Windows QA: use an isolated pet and a solid backing window, never the chat DB."""
import ctypes as C
from pathlib import Path
from tempfile import TemporaryDirectory

import live2d
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.desktop.catalog import DEFAULTS, PROJECT_ROOT
from app.desktop.window import Pet


def check(drag_only=False):
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(24)
    fmt.setVersion(2, 1)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    live2d.init()
    user = C.windll.user32
    class Point(C.Structure):
        _fields_ = [('x', C.c_long), ('y', C.c_long)]
    user.WindowFromPoint.argtypes = [Point]
    user.WindowFromPoint.restype = C.c_void_p
    user.GetAncestor.argtypes = [C.c_void_p, C.c_uint]
    user.GetAncestor.restype = C.c_void_p
    from PySide6.QtGui import QCursor
    original = QCursor.pos()
    with TemporaryDirectory(dir=PROJECT_ROOT/'var') as temp:
        area=app.primaryScreen().availableGeometry()
        base=QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        base.setStyleSheet('background: rgb(48,65,83);')
        base.setGeometry(area.x()+60,area.y()+60,min(700,area.width()-60),min(900,area.height()-60))
        base.show()
        pet=Pet({**DEFAULTS,'model':'adv_live2d_mutsumi_007_casual_spring_01','scale':1.65,
                 'x':base.x()+8,'y':base.y()+8},Path(temp))
        pet.raise_()
        try:
            QTest.qWait(1800)
            assert pet.model and pet._shape, 'model/hitmap did not load'
            def owner(point):
                pos=pet.mapToGlobal(point)
                QCursor.setPos(pos)
                QTest.qWait(180)
                pt=Point()
                user.GetCursorPos(C.byref(pt))
                return user.GetAncestor(user.WindowFromPoint(pt),2)
            hit=next(r.center() for r in sorted(pet._shape,key=lambda r:r.width()*r.height(),reverse=True) if pet._shape.contains(r.center()))
            if not drag_only:
                assert owner(hit)==int(pet.winId()), ('body did not receive input',pet._passthrough, hit,pet.mapFromGlobal(QCursor.pos()),pet.geometry())
            if not drag_only:
                assert owner(QPoint(10,50))==int(base.winId()), ('transparent corner did not pass input',pet._passthrough)
            assert pet.mask().isEmpty()
            for game in (False,True):
                pet.command({'action':'budget','game':game})
                QTest.qWait(550)
                img=pet.grabFramebuffer()
                assert list(pet.render_pass.sizes[:2])==[img.width(),img.height()]
                assert img.hasAlphaChannel()
                # Verify composition on our own solid backing at a transparent point.
                corner=pet.mapToGlobal(QPoint(14,60))
                screen=app.screenAt(corner)
                sample=screen.grabWindow(0,corner.x()-screen.geometry().x(),corner.y()-screen.geometry().y(),1,1).toImage()
                color=sample.pixelColor(0,0)
                assert max(abs(a-b) for a,b in zip(color.getRgb()[:3],(48,65,83), strict=False))<6, color.getRgb()
                from PySide6.QtGui import QImage
                rgba=img.convertToFormat(QImage.Format.Format_RGBA8888)
                alpha=bytes(rgba.constBits())[3::4]
                w=img.width()
                assert max(alpha[:w]+alpha[-w:]+alpha[::w]+alpha[w-1::w])==0, 'figure cropped at frame border'

                # Export just our own RGBA frame, never a screenshot of the user's desktop.
                if not game:
                    image_path=PROJECT_ROOT/'var'/'desktop-native-full.png'
                    assert img.save(str(image_path))
                print('pixels', img.width(),img.height(),'fps',pet.target_fps,'game',game,flush=True)
            # Exercise the actual press / move / release handlers, not only the geometry helper.
            hit=next(r.center() for r in sorted(pet._shape,key=lambda r:r.width()*r.height(),reverse=True) if pet._shape.contains(r.center()))
            dest=QPoint(area.left()-hit.x()+12,pet.y())
            delta=dest-pet.pos()
            from PySide6.QtCore import QEvent, QPointF
            from PySide6.QtGui import QMouseEvent
            def mouse(kind,local,global_pos,button,buttons):
                e=QMouseEvent(kind,QPointF(local),QPointF(global_pos),button,buttons,Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(pet,e)
            left=Qt.MouseButton.LeftButton
            none=Qt.MouseButton.NoButton
            start=pet.mapToGlobal(hit)
            mouse(QEvent.Type.MouseButtonPress,hit,start,left,left)
            mouse(QEvent.Type.MouseMove,hit+delta,start+delta,none,left)
            mouse(QEvent.Type.MouseButtonRelease,hit,start+delta,left,none)
            QTest.qWait(650)
            assert pet.pos()==dest, (pet.pos(),dest)
            assert (pet.config['x'],pet.config['y'])==(dest.x(),dest.y())
            restored=Pet(dict(pet.config),Path(temp))
            try:
                QTest.qWait(1200)
                assert restored._shape and restored.pos()==dest,(restored.pos(),dest)
            finally:
                restored.hide()
                restored.telemetry.stop()
                restored.frame.stop()
                restored.pointer_timer.stop()
                restored.release_context()
                restored.deleteLater()
            pet.change(x=area.right()+3000,y=area.bottom()+3000)
            QTest.qWait(650)
            assert any(sc.availableGeometry().contains(pet.geometry()) for sc in app.screens())
            print('partial drag/release, saved placement on reopen, lost-window recovery: PASS',flush=True)
        finally:
            if not drag_only:
                QCursor.setPos(original)
            pet.exit_pet()
            pet.release_context()
            base.close()
            live2d.dispose()


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--drag-only',action='store_true',help='Leave the system cursor alone; deliver Qt drag events directly.')
    check(parser.parse_args().drag_only)
