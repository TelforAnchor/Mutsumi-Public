"""离屏验收，使用 .venv-desktop 的 python -m tools.check_desktop_sampling。"""

import argparse
import ctypes
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import live2d
from OpenGL import GL
from PySide6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext, QSurfaceFormat

from app.desktop.assets import prepare_model
from app.desktop.catalog import catalog
from app.desktop.native_pass import NativePass
from app.desktop.sampling import ModelSampler


def binding(index):
    value = ctypes.c_int()
    GL.glGetIntegeri_v(GL.GL_SAMPLER_BINDING, index, ctypes.byref(value))
    return value.value


def check_case(context, path, count, cube):
    # 预留低编号并保持其存活，覆盖旧实现遇到非二维纹理中断、漏处理和越界修改。
    textures = list(GL.glGenTextures(count)) if count else []
    for texture in textures:
        GL.glBindTexture(GL.GL_TEXTURE_2D, texture)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
    GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
    if cube:
        cube_id = GL.glGenTextures(1)
        GL.glBindTexture(GL.GL_TEXTURE_CUBE_MAP, cube_id)
    model = live2d.Model()
    model.LoadModelJson(str(path))
    model.Resize(360, 520)
    model.Update(0)
    render = NativePass()
    sampler = ModelSampler(context)
    assert sampler.handle, "此验收需要支持独立采样器及各向异性过滤的驱动"
    level = ctypes.c_float()
    GL.glGetSamplerParameterfv(sampler.handle, 0x84FE, ctypes.byref(level))
    assert level.value == min(16.0, float(GL.glGetFloatv(0x84FF)))
    previous = GL.glGenSamplers(1)
    try:
        def frame(filtered):
            render.begin(360, 520)
            if filtered:
                GL.glBindSampler(0, previous)
                sampler.draw(model)
                assert binding(0) == previous
                GL.glBindSampler(0, 0)
            else:
                model.Draw()
            return bytes(GL.glReadPixels(0, 0, 360, 520, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE))

        before = frame(False)
        sharpened = frame(True)
        assert max(sharpened[3::4]) > 0 and before != sharpened
        assert before == frame(False)

        def fail_draw():
            assert binding(0) == sampler.handle and binding(1) == 0
            raise RuntimeError("模拟绘制异常")

        GL.glBindSampler(0, previous)
        GL.glActiveTexture(GL.GL_TEXTURE1)
        try:
            sampler.draw(SimpleNamespace(Draw=fail_draw))
        except RuntimeError as exc:
            assert str(exc) == "模拟绘制异常"
        else:
            raise AssertionError("绘制异常被吞掉")
        assert binding(0) == previous and binding(1) == 0
        assert GL.glGetIntegerv(GL.GL_ACTIVE_TEXTURE) == GL.GL_TEXTURE1
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for texture in textures:
            GL.glBindTexture(GL.GL_TEXTURE_2D, texture)
            assert GL.glGetTexParameterfv(GL.GL_TEXTURE_2D, 0x84FE) == 1
        if cube:
            assert GL.glGetIntegerv(GL.GL_TEXTURE_BINDING_CUBE_MAP) == cube_id
        print(f"预留 {count} 张二维纹理，立方体 {cube}，{level.value:g}× 过滤与状态还原通过")
    finally:
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindSampler(0, 0)
        GL.glDeleteSamplers(1, [previous])
        sampler.close()
        render.close()
        model = None
        if cube:
            textures.append(cube_id)
        if textures:
            GL.glDeleteTextures(len(textures), textures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="逐一验证所有服装")
    args = parser.parse_args()
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(24)
    fmt.setVersion(2, 1)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QGuiApplication([])
    surface = QOffscreenSurface()
    surface.setFormat(fmt)
    surface.create()
    context = QOpenGLContext()
    context.setFormat(fmt)
    assert context.create() and context.makeCurrent(surface)
    live2d.init()
    try:
        live2d.glInit()
        live2d.setLogLevel(live2d.LogLevels.LV_ERROR)
        disabled = ModelSampler(SimpleNamespace(hasExtension=lambda _: False))
        assert disabled.draw(SimpleNamespace(Draw=lambda: "fallback")) == "fallback"
        items = [m for m in catalog() if args.all or m["id"] == "adv_live2d_mutsumi_007_library_vest_pants_01"]
        assert items
        print(GL.glGetString(GL.GL_RENDERER).decode())
        for item in items:
            print(item["label"], flush=True)
            with TemporaryDirectory() as temp:
                path = prepare_model(item, Path(temp))
                for count, cube in [(0, False), (0, True), (70, True), (256, True)]:
                    check_case(context, path, count, cube)
    finally:
        live2d.dispose()
        context.doneCurrent()
        app.quit()


if __name__ == "__main__":
    main()
