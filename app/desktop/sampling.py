"""Live2D 主贴图的采样器。所有操作都在所属 OpenGL 上下文有效时进行。"""

import ctypes
import logging

from OpenGL import GL
from OpenGL.error import Error as OpenGLError

log = logging.getLogger(__name__)
_ANISOTROPY = 0x84FE
_MAX_ANISOTROPY = 0x84FF


class ModelSampler:
    """live2d-py 1.0 的 Cubism 着色器用单元 0 采样主贴图，单元 1 负责遮罩。"""

    def __init__(self, context):
        self.handle = 0
        try:
            if not (context.hasExtension(b"GL_EXT_texture_filter_anisotropic")
                    or context.hasExtension(b"GL_ARB_texture_filter_anisotropic")):
                log.info("当前驱动不支持各向异性过滤，沿用模型采样设置")
                return
            if not all((GL.glGenSamplers, GL.glBindSampler, GL.glGetIntegeri_v,
                        GL.glSamplerParameteri, GL.glSamplerParameterf, GL.glDeleteSamplers)):
                log.info("当前驱动不支持独立采样器，沿用模型采样设置")
                return
            limit = min(16.0, float(GL.glGetFloatv(_MAX_ANISOTROPY)))
            if limit <= 1.0:
                return
            self.handle = int(GL.glGenSamplers(1))
            GL.glSamplerParameteri(self.handle, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
            GL.glSamplerParameteri(self.handle, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
            GL.glSamplerParameterf(self.handle, _ANISOTROPY, limit)
        except OpenGLError as exc:
            log.warning("无法创建桌宠采样器，沿用模型采样设置：%s", exc)
            self.close()

    def draw(self, model):
        if self.handle:
            previous = ctypes.c_int()
            try:
                # Qt 或 SDK 可能切换当前活动单元，必须按索引查询。
                GL.glGetIntegeri_v(GL.GL_SAMPLER_BINDING, 0, ctypes.byref(previous))
                GL.glBindSampler(0, self.handle)
            except OpenGLError as exc:
                log.warning("桌宠采样器不可用，沿用模型采样设置：%s", exc)
                self.close()
            else:
                try:
                    return model.Draw()
                finally:
                    GL.glBindSampler(0, previous.value)
        return model.Draw()

    def close(self):
        if self.handle:
            try:
                GL.glDeleteSamplers(1, [self.handle])
            except OpenGLError as exc:
                log.warning("释放桌宠采样器失败：%s", exc)
            self.handle = 0
