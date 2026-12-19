"""C++ render-pass ABI. Native handles are created/destroyed on Qt's GL thread."""
import ctypes as C
from pathlib import Path


class NativePass:
    def __init__(self):
        self.lib = lib = C.CDLL(str(Path(__file__).parent / 'bin' / 'pet_render_hd.dll'))
        u8 = C.POINTER(C.c_ubyte)
        for name, args, result in [
            ('pet_create', [], C.c_void_p), ('pet_destroy', [C.c_void_p], None),
            ('pet_pointer_passthrough', [C.c_void_p, C.c_int, C.c_int], None),
            ('pet_is_layered', [C.c_void_p], C.c_int),
            ('pet_begin', [C.c_void_p, C.c_int, C.c_int], C.c_int),
            ('pet_present', [C.c_void_p, C.c_uint, C.c_int, u8, C.POINTER(C.c_int)], C.c_int),
            ('pet_fullscreen', [], C.c_bool),
        ]:
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result
        self.handle = lib.pet_create()
        if not self.handle:
            raise RuntimeError('显卡驱动未提供 OpenGL FBO / PBO / 同步对象，请检查硬件 OpenGL 驱动')
        self.pixels = (C.c_ubyte * (144 * 144 * 4))()
        self.sizes = (C.c_int * 4)()

    def begin(self, width, height):
        if not self.lib.pet_begin(self.handle, width, height):
            raise RuntimeError('无法分配桌宠原生渲染缓冲')

    def present(self, target, sample):
        if self.lib.pet_present(self.handle, target, sample, self.pixels, self.sizes):
            w, h = self.sizes[2:]
            return C.string_at(self.pixels, w*h*4), w, h

    def close(self):
        if self.handle:
            self.lib.pet_destroy(self.handle)
            self.handle = None
