// Windows x64 render pass. All GL objects belong to the calling Qt context.
// The color target matches the physical window. Only the small pointer hit map
// crosses to the CPU, using a fenced PBO and a zero-timeout poll.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <GL/gl.h>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <new>

#define API extern "C" __declspec(dllexport)
using Sync=void*;
constexpr GLenum FB=0x8D40, READ=0x8CA8, DRAW=0x8CA9, COLOR=0x8CE0,
    PACK=0x88EB, STREAM=0x88E1, READ_ONLY=0x88B8, COMPLETE=0x8CD5;
template<class T> bool get(T& ptr, const char* name) {
    PROC p=wglGetProcAddress(name);
    if(!p || reinterpret_cast<uintptr_t>(p)<=3 || reinterpret_cast<uintptr_t>(p)==UINTPTR_MAX) return false;
    ptr=reinterpret_cast<T>(p); return true;
}
struct Pass {
    void (APIENTRY *gen)(GLsizei,GLuint*), (APIENTRY *del)(GLsizei,const GLuint*);
    void (APIENTRY *bind)(GLenum,GLuint), (APIENTRY *attach)(GLenum,GLenum,GLenum,GLuint,GLint);
    GLenum (APIENTRY *check)(GLenum);
    void (APIENTRY *blit)(GLint,GLint,GLint,GLint,GLint,GLint,GLint,GLint,GLbitfield,GLenum);
    void (APIENTRY *genbuf)(GLsizei,GLuint*), (APIENTRY *delbuf)(GLsizei,const GLuint*);
    void (APIENTRY *bindbuf)(GLenum,GLuint), (APIENTRY *alloc)(GLenum,ptrdiff_t,const void*,GLenum);
    void* (APIENTRY *map)(GLenum,GLenum); GLboolean (APIENTRY *unmap)(GLenum);
    Sync (APIENTRY *fence)(GLenum,GLbitfield);
    GLenum (APIENTRY *wait)(Sync,GLbitfield,unsigned long long);
    void (APIENTRY *delsync)(Sync);
    GLuint f[2]{}, tex[2]{}, pbo{}; Sync pending{};
    int w{},h{},mw{},mh{},destw{},desth{};
    bool init() {
        return get(gen,"glGenFramebuffers") && get(del,"glDeleteFramebuffers") && get(bind,"glBindFramebuffer")
            && get(attach,"glFramebufferTexture2D") && get(check,"glCheckFramebufferStatus") && get(blit,"glBlitFramebuffer")
            && get(genbuf,"glGenBuffers") && get(delbuf,"glDeleteBuffers") && get(bindbuf,"glBindBuffer")
            && get(alloc,"glBufferData") && get(map,"glMapBuffer") && get(unmap,"glUnmapBuffer")
            && get(fence,"glFenceSync") && get(wait,"glClientWaitSync") && get(delsync,"glDeleteSync");
    }
    void clear() {
        if(pending) delsync(pending);
        pending=nullptr;
        if(pbo) delbuf(1,&pbo);
        if(f[0]) del(2,f);
        if(tex[0]) glDeleteTextures(2,tex);
        pbo=0; f[0]=f[1]=tex[0]=tex[1]=0; w=h=0;
    }
    bool resize(int dw,int dh) {
        destw=dw; desth=dh;
        int nw=dw, nh=dh;
        if(w==nw && h==nh) return true;
        clear(); w=nw;h=nh;
        double m=std::min(1.,144./std::max(w,h));
        mw=std::max(1,int(std::round(w*m)));mh=std::max(1,int(std::round(h*m)));
        gen(2,f); glGenTextures(2,tex);
        for(int i=0;i<2;++i){
            glBindTexture(GL_TEXTURE_2D,tex[i]);
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
            glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA8,i?mw:w,i?mh:h,0,GL_RGBA,GL_UNSIGNED_BYTE,nullptr);
            bind(FB,f[i]);attach(FB,COLOR,GL_TEXTURE_2D,tex[i],0);
            if(check(FB)!=COMPLETE){clear();return false;}
        }
        glBindTexture(GL_TEXTURE_2D,0);
        genbuf(1,&pbo);bindbuf(PACK,pbo);alloc(PACK,mw*mh*4,nullptr,STREAM);bindbuf(PACK,0);
        return true;
    }
};
API Pass* pet_create() {
    auto p=new(std::nothrow) Pass{};
    if(p && p->init()) return p;
    delete p;return nullptr;
}
API void pet_destroy(Pass* p) {if(p){p->clear();delete p;}}
API int pet_begin(Pass* p,int w,int h) {
    if(!p || w<=0 || h<=0 || !p->resize(w,h)) return 0;
    p->bind(FB,p->f[0]);glViewport(0,0,p->w,p->h);glDisable(GL_SCISSOR_TEST);
    glColorMask(GL_TRUE,GL_TRUE,GL_TRUE,GL_TRUE);glClearColor(0,0,0,0);glClear(GL_COLOR_BUFFER_BIT);
    return 1;
}
// Return pixels only when the GPU has finished. Never wait for this frame.
API int pet_present(Pass* p,GLuint dest,int sample,unsigned char* pixels,int* sizes) {
    sizes[0]=p->w;sizes[1]=p->h;sizes[2]=p->mw;sizes[3]=p->mh;
    int ready=0;glDisable(GL_SCISSOR_TEST);
    p->bind(READ,p->f[0]); p->bind(DRAW,dest);
    p->blit(0,0,p->w,p->h,0,0,p->destw,p->desth,GL_COLOR_BUFFER_BIT,GL_NEAREST);
    if(p->pending){
        GLenum r=p->wait(p->pending,0,0);
        if(r==0x911A || r==0x911C){
            p->bindbuf(PACK,p->pbo); auto ptr=p->map(PACK,READ_ONLY);
            if(ptr){memcpy(pixels,ptr,p->mw*p->mh*4);ready=p->unmap(PACK)?1:0;}
            p->bindbuf(PACK,0);p->delsync(p->pending);p->pending=nullptr;
        }else if(r==0x911D){p->delsync(p->pending);p->pending=nullptr;}
    }
    if(sample && !p->pending){
        p->bind(DRAW,p->f[1]); p->blit(0,0,p->w,p->h,0,0,p->mw,p->mh,GL_COLOR_BUFFER_BIT,GL_LINEAR);
        p->bind(READ,p->f[1]);p->bindbuf(PACK,p->pbo);
        glPushClientAttrib(GL_CLIENT_PIXEL_STORE_BIT);
        glPixelStorei(GL_PACK_ALIGNMENT,1);glPixelStorei(GL_PACK_ROW_LENGTH,0);
        glPixelStorei(GL_PACK_SKIP_PIXELS,0);glPixelStorei(GL_PACK_SKIP_ROWS,0);
        glReadPixels(0,0,p->mw,p->mh,GL_RGBA,GL_UNSIGNED_BYTE,nullptr);
        glPopClientAttrib();p->bindbuf(PACK,0);p->pending=p->fence(0x9117,0);
    }
    p->bind(FB,dest);glViewport(0,0,p->destw,p->desth);return ready;
}
API bool pet_fullscreen() {
    HWND h=GetForegroundWindow();if(!h || h==GetShellWindow() || h==GetDesktopWindow())return false;
    DWORD pid=0;GetWindowThreadProcessId(h,&pid);if(pid==GetCurrentProcessId())return false;
    wchar_t cls[64]={};GetClassNameW(h,cls,64);
    if(!wcscmp(cls,L"Progman") || !wcscmp(cls,L"WorkerW") || !wcscmp(cls,L"Shell_TrayWnd"))return false;
    RECT r;MONITORINFO mi={sizeof(mi)};
    if(!GetWindowRect(h,&r) || !GetMonitorInfoW(MonitorFromWindow(h,MONITOR_DEFAULTTONULL),&mi))return false;
    return r.left<=mi.rcMonitor.left && r.top<=mi.rcMonitor.top && r.right>=mi.rcMonitor.right && r.bottom>=mi.rcMonitor.bottom;
}

// Borrow the layered-window style only while the cursor is over empty space.
// Preserve other Qt-owned bits, including pre-existing layered state.
API void pet_pointer_passthrough(HWND hwnd,int pass,int hadLayered) {
    LONG_PTR style=GetWindowLongPtrW(hwnd,GWL_EXSTYLE);
    LONG_PTR next=pass ? style | WS_EX_LAYERED | WS_EX_TRANSPARENT : style & ~LONG_PTR(WS_EX_TRANSPARENT);
    if(!pass && !hadLayered) next &= ~LONG_PTR(WS_EX_LAYERED);
    if(next!=style) SetWindowLongPtrW(hwnd,GWL_EXSTYLE,next);
}
API int pet_is_layered(HWND hwnd) {
    return (GetWindowLongPtrW(hwnd,GWL_EXSTYLE)&WS_EX_LAYERED)!=0;
}
