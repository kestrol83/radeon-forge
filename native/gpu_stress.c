/*
 * RadeonForge Native GPU Stress & VRAM Integrity Runner (v0.2.0)
 * Headless EGL + OpenGL ES 3.1 Compute Shader stress/benchmark tool for Linux (amdgpu/Mesa).
 *
 * Hardened against amdgpu driver resets / context loss:
 *   - Requests EGL_LOSE_CONTEXT_ON_RESET_EXT when supported
 *   - Checks glGetGraphicsResetStatus() on every dispatch
 *   - Detects per-dispatch stalls (>1.5s single dispatch hang)
 *   - Fails immediately if glMapBufferRange() returns NULL or GL error occurs
 *   - Verifies finite non-zero compute output & bit-exact VRAM checksums
 */

#define _POSIX_C_SOURCE 200809L
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl31.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef EGL_CONTEXT_OPENGL_RESET_NOTIFICATION_STRATEGY_EXT
#define EGL_CONTEXT_OPENGL_RESET_NOTIFICATION_STRATEGY_EXT 0x3138
#endif
#ifndef EGL_LOSE_CONTEXT_ON_RESET_EXT
#define EGL_LOSE_CONTEXT_ON_RESET_EXT 0x31BF
#endif

typedef GLenum (*PFNGLGETGRAPHICSRESETSTATUSPROC_LOCAL)(void);
static PFNGLGETGRAPHICSRESETSTATUSPROC_LOCAL pfn_get_reset_status = NULL;

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static GLenum check_gpu_reset(void) {
    if (pfn_get_reset_status) {
        GLenum st = pfn_get_reset_status();
        if (st != GL_NO_ERROR) {
            return st;
        }
    }
    return GL_NO_ERROR;
}

static const char *COMPUTE_SHADER_SRC =
    "#version 310 es\n"
    "layout(local_size_x = 256) in;\n"
    "layout(std430, binding = 0) buffer DataBuf { vec4 data[]; };\n"
    "uniform uint u_iters;\n"
    "uniform float u_seed;\n"
    "void main() {\n"
    "    uint idx = gl_GlobalInvocationID.x;\n"
    "    vec4 a = data[idx] + vec4(u_seed, u_seed * 1.13, u_seed * 0.77, u_seed * 1.41);\n"
    "    vec4 b = vec4(1.000123, 0.999871, 1.000311, 0.999619);\n"
    "    vec4 c = vec4(0.000137, -0.000119, 0.000091, -0.000173);\n"
    "    for (uint i = 0u; i < u_iters; ++i) {\n"
    "        a = a * b + c;\n"
    "        b = b * vec4(0.999991) + a * 0.00001;\n"
    "        a = a * vec4(0.999913) - c;\n"
    "        a = clamp(a, vec4(-1000.0), vec4(1000.0));\n"
    "    }\n"
    "    data[idx] = a;\n"
    "}\n";

static const char *VRAM_SHADER_SRC =
    "#version 310 es\n"
    "layout(local_size_x = 256) in;\n"
    "layout(std430, binding = 0) buffer SrcBuf { uint src[]; };\n"
    "layout(std430, binding = 1) buffer DstBuf { uint dst[]; };\n"
    "uniform uint u_count;\n"
    "uniform uint u_salt;\n"
    "void main() {\n"
    "    uint idx = gl_GlobalInvocationID.x;\n"
    "    if (idx >= u_count) return;\n"
    "    uint v = src[idx];\n"
    "    v ^= (u_salt + idx * 2654435761u);\n"
    "    v = (v << 7u) | (v >> 25u);\n"
    "    v ^= (u_salt * 1664525u + 1013904223u);\n"
    "    dst[idx] = v;\n"
    "}\n";

static GLuint compile_compute(const char *src) {
    GLuint sh = glCreateShader(GL_COMPUTE_SHADER);
    glShaderSource(sh, 1, &src, NULL);
    glCompileShader(sh);
    GLint ok = 0;
    glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[1024];
        glGetShaderInfoLog(sh, sizeof(log), NULL, log);
        fprintf(stderr, "Shader compile error: %s\n", log);
        return 0;
    }
    GLuint prog = glCreateProgram();
    glAttachShader(prog, sh);
    glLinkProgram(prog);
    glDeleteShader(sh);
    glGetProgramiv(prog, GL_LINK_STATUS, &ok);
    if (!ok) {
        char log[1024];
        glGetProgramInfoLog(prog, sizeof(log), NULL, log);
        fprintf(stderr, "Program link error: %s\n", log);
        return 0;
    }
    return prog;
}

static EGLDisplay init_headless_egl(EGLContext *out_ctx) {
    PFNEGLGETPLATFORMDISPLAYEXTPROC get_platform_display =
        (PFNEGLGETPLATFORMDISPLAYEXTPROC)eglGetProcAddress("eglGetPlatformDisplayEXT");

    EGLDisplay dpy = EGL_NO_DISPLAY;
    if (get_platform_display) {
        dpy = get_platform_display(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL);
    }
    if (dpy == EGL_NO_DISPLAY) {
        dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    }
    if (dpy == EGL_NO_DISPLAY) {
        return EGL_NO_DISPLAY;
    }

    EGLint major = 0, minor = 0;
    if (!eglInitialize(dpy, &major, &minor)) {
        return EGL_NO_DISPLAY;
    }

    if (!eglBindAPI(EGL_OPENGL_ES_API)) {
        eglTerminate(dpy);
        return EGL_NO_DISPLAY;
    }

    const EGLint cfg_attribs[] = {
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
        EGL_NONE
    };
    EGLConfig cfg;
    EGLint num_cfg = 0;
    EGLConfig chosen = NULL;
    if (eglChooseConfig(dpy, cfg_attribs, &cfg, 1, &num_cfg) && num_cfg > 0) {
        chosen = cfg;
    }

    // Try robust context first so GPU reset immediately flags context loss
    const EGLint robust_attribs[] = {
        EGL_CONTEXT_MAJOR_VERSION, 3,
        EGL_CONTEXT_MINOR_VERSION, 1,
        EGL_CONTEXT_OPENGL_RESET_NOTIFICATION_STRATEGY_EXT, EGL_LOSE_CONTEXT_ON_RESET_EXT,
        EGL_NONE
    };
    EGLContext ctx = eglCreateContext(dpy, chosen, EGL_NO_CONTEXT, robust_attribs);
    if (ctx == EGL_NO_CONTEXT) {
        const EGLint fallback_attribs[] = {
            EGL_CONTEXT_MAJOR_VERSION, 3,
            EGL_CONTEXT_MINOR_VERSION, 1,
            EGL_NONE
        };
        ctx = eglCreateContext(dpy, chosen, EGL_NO_CONTEXT, fallback_attribs);
    }
    if (ctx == EGL_NO_CONTEXT) {
        eglTerminate(dpy);
        return EGL_NO_DISPLAY;
    }

    if (!eglMakeCurrent(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, ctx)) {
        eglDestroyContext(dpy, ctx);
        eglTerminate(dpy);
        return EGL_NO_DISPLAY;
    }

    pfn_get_reset_status = (PFNGLGETGRAPHICSRESETSTATUSPROC_LOCAL)eglGetProcAddress("glGetGraphicsResetStatus");
    if (!pfn_get_reset_status) {
        pfn_get_reset_status = (PFNGLGETGRAPHICSRESETSTATUSPROC_LOCAL)eglGetProcAddress("glGetGraphicsResetStatusEXT");
    }
    if (!pfn_get_reset_status) {
        pfn_get_reset_status = (PFNGLGETGRAPHICSRESETSTATUSPROC_LOCAL)eglGetProcAddress("glGetGraphicsResetStatusKHR");
    }

    *out_ctx = ctx;
    return dpy;
}

static int run_compute_stress(double duration_sec, uint32_t workgroups, uint32_t iters) {
    GLuint prog = compile_compute(COMPUTE_SHADER_SRC);
    if (!prog) return 2;

    size_t elems = (size_t)workgroups * 256u;
    size_t bytes = elems * 4 * sizeof(float);
    float *init = (float *)malloc(bytes);
    if (!init) return 3;
    for (size_t i = 0; i < elems * 4; ++i) {
        init[i] = (float)((i % 97) + 1) * 0.01f;
    }

    GLuint buf = 0;
    glGenBuffers(1, &buf);
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, buf);
    glBufferData(GL_SHADER_STORAGE_BUFFER, (GLsizeiptr)bytes, init, GL_DYNAMIC_COPY);
    glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, buf);
    free(init);

    glUseProgram(prog);
    GLint loc_iters = glGetUniformLocation(prog, "u_iters");
    GLint loc_seed = glGetUniformLocation(prog, "u_seed");
    glUniform1ui(loc_iters, iters);

    // Warmup dispatch
    glUniform1f(loc_seed, 0.1f);
    glDispatchCompute(workgroups, 1, 1);
    glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
    glFinish();

    GLenum rst = check_gpu_reset();
    if (rst != GL_NO_ERROR) {
        printf("{\"ok\":false,\"mode\":\"compute\",\"gpu_reset\":true,\"error\":\"gpu_reset_0x%x\"}\n", rst);
        glDeleteBuffers(1, &buf);
        glDeleteProgram(prog);
        return 6;
    }

    double t0 = now_sec();
    double t_end = t0 + duration_sec;
    uint64_t dispatches = 0;
    double max_dispatch_s = 0.0;

    while (now_sec() < t_end) {
        double d0 = now_sec();
        glUniform1f(loc_seed, (float)(dispatches % 100) * 0.01f + 0.05f);
        glDispatchCompute(workgroups, 1, 1);
        glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
        glFinish();
        double dt = now_sec() - d0;
        if (dt > max_dispatch_s) max_dispatch_s = dt;

        rst = check_gpu_reset();
        if (rst != GL_NO_ERROR) {
            printf("{\"ok\":false,\"mode\":\"compute\",\"gpu_reset\":true,\"error\":\"gpu_reset_0x%x\"}\n", rst);
            glDeleteBuffers(1, &buf);
            glDeleteProgram(prog);
            return 6;
        }
        GLenum err = glGetError();
        if (err != GL_NO_ERROR) {
            printf("{\"ok\":false,\"mode\":\"compute\",\"gpu_reset\":true,\"error\":\"gl_error_0x%x\"}\n", err);
            glDeleteBuffers(1, &buf);
            glDeleteProgram(prog);
            return 4;
        }
        // Single dispatch taking > 1.5s indicates an amdgpu ring hang / GPU reset recovery
        if (dt > 1.5) {
            printf("{\"ok\":false,\"mode\":\"compute\",\"gpu_reset\":true,\"error\":\"dispatch_stall_%.2fs\"}\n", dt);
            glDeleteBuffers(1, &buf);
            glDeleteProgram(prog);
            return 7;
        }
        dispatches++;
    }

    double elapsed = now_sec() - t0;

    // Strictly verify mapped buffer readback (NULL map = GPU reset/context loss!)
    int valid = 0;
    int nonzero = 0;
    float *mapped = (float *)glMapBufferRange(GL_SHADER_STORAGE_BUFFER, 0, 4096 * sizeof(float), GL_MAP_READ_BIT);
    if (mapped != NULL) {
        valid = 1;
        for (int i = 0; i < 4096; ++i) {
            if (!isfinite(mapped[i])) {
                valid = 0;
                break;
            }
            if (fabsf(mapped[i]) > 1e-6f) {
                nonzero = 1;
            }
        }
        if (!glUnmapBuffer(GL_SHADER_STORAGE_BUFFER)) {
            valid = 0;
        }
    }

    rst = check_gpu_reset();
    GLenum end_err = glGetError();
    if (rst != GL_NO_ERROR || end_err != GL_NO_ERROR || !nonzero || dispatches < 3) {
        valid = 0;
    }

    double total_flops = (double)dispatches * (double)elems * (double)iters * 24.0;
    double gflops = elapsed > 0.0 ? (total_flops / elapsed) / 1e9 : 0.0;

    const char *renderer = (const char *)glGetString(GL_RENDERER);
    const char *err_str = "";
    if (!valid) {
        if (rst != GL_NO_ERROR) err_str = "gpu_reset_on_readback";
        else if (mapped == NULL) err_str = "buffer_map_failed";
        else if (end_err != GL_NO_ERROR) err_str = "gl_error_on_readback";
        else if (dispatches < 3) err_str = "too_few_dispatches";
        else err_str = "invalid_compute_output";
    }

    printf("{\"ok\":%s,\"mode\":\"compute\",\"valid\":%s,\"gpu_reset\":%s,\"error\":\"%s\",\"elapsed_s\":%.3f,\"max_dispatch_s\":%.3f,\"dispatches\":%llu,\"score\":%.2f,\"unit\":\"GFLOPS\",\"renderer\":\"%s\"}\n",
           valid ? "true" : "false",
           valid ? "true" : "false",
           (rst != GL_NO_ERROR || mapped == NULL) ? "true" : "false",
           err_str,
           elapsed,
           max_dispatch_s,
           (unsigned long long)dispatches,
           gflops,
           renderer ? renderer : "unknown");

    glDeleteBuffers(1, &buf);
    glDeleteProgram(prog);
    return valid ? 0 : 5;
}

static uint32_t expected_step(uint32_t v, uint32_t idx, uint32_t salt) {
    v ^= (salt + idx * 2654435761u);
    v = (v << 7u) | (v >> 25u);
    v ^= (salt * 1664525u + 1013904223u);
    return v;
}

static int run_vram_stress(double duration_sec, uint32_t mb_per_buf) {
    GLuint prog = compile_compute(VRAM_SHADER_SRC);
    if (!prog) return 2;

    uint32_t count = (mb_per_buf * 1024u * 1024u) / sizeof(uint32_t);
    size_t bytes = (size_t)count * sizeof(uint32_t);
    uint32_t *init = (uint32_t *)malloc(bytes);
    if (!init) return 3;
    for (uint32_t i = 0; i < count; ++i) {
        init[i] = (i * 2246822519u) ^ 0xA5A55A5Au;
    }

    GLuint bufs[2] = {0, 0};
    glGenBuffers(2, bufs);
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[0]);
    glBufferData(GL_SHADER_STORAGE_BUFFER, (GLsizeiptr)bytes, init, GL_DYNAMIC_COPY);
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[1]);
    glBufferData(GL_SHADER_STORAGE_BUFFER, (GLsizeiptr)bytes, NULL, GL_DYNAMIC_COPY);

    glUseProgram(prog);
    GLint loc_count = glGetUniformLocation(prog, "u_count");
    GLint loc_salt = glGetUniformLocation(prog, "u_salt");
    glUniform1ui(loc_count, count);

    uint32_t groups = (count + 255u) / 256u;
    int parity = 0;

    const int SAMPLES = 256;
    uint32_t sample_idx[256];
    uint32_t sample_val[256];
    for (int s = 0; s < SAMPLES; ++s) {
        uint32_t idx = (uint32_t)(((uint64_t)s * (count - 1)) / (SAMPLES - 1));
        sample_idx[s] = idx;
        sample_val[s] = init[idx];
    }
    free(init);

    double t0 = now_sec();
    double t_end = t0 + duration_sec;
    uint64_t passes = 0;

    while (now_sec() < t_end) {
        double d0 = now_sec();
        uint32_t salt = (uint32_t)(passes * 7919u + 17u);
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, bufs[parity]);
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 1, bufs[1 - parity]);
        glUniform1ui(loc_salt, salt);
        glDispatchCompute(groups, 1, 1);
        glMemoryBarrier(GL_SHADER_STORAGE_BARRIER_BIT);
        glFinish();
        double dt = now_sec() - d0;

        GLenum rst = check_gpu_reset();
        if (rst != GL_NO_ERROR) {
            printf("{\"ok\":false,\"mode\":\"vram\",\"gpu_reset\":true,\"error\":\"gpu_reset_0x%x\"}\n", rst);
            glDeleteBuffers(2, bufs);
            glDeleteProgram(prog);
            return 6;
        }
        GLenum err = glGetError();
        if (err != GL_NO_ERROR) {
            printf("{\"ok\":false,\"mode\":\"vram\",\"gpu_reset\":true,\"error\":\"gl_error_0x%x\"}\n", err);
            glDeleteBuffers(2, bufs);
            glDeleteProgram(prog);
            return 4;
        }
        if (dt > 1.5) {
            printf("{\"ok\":false,\"mode\":\"vram\",\"gpu_reset\":true,\"error\":\"vram_dispatch_stall_%.2fs\"}\n", dt);
            glDeleteBuffers(2, bufs);
            glDeleteProgram(prog);
            return 7;
        }

        for (int s = 0; s < SAMPLES; ++s) {
            sample_val[s] = expected_step(sample_val[s], sample_idx[s], salt);
        }
        parity = 1 - parity;
        passes++;
    }

    double elapsed = now_sec() - t0;

    int mismatches = 0;
    glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[parity]);
    const uint32_t *mapped = (const uint32_t *)glMapBufferRange(
        GL_SHADER_STORAGE_BUFFER, 0, (GLsizeiptr)bytes, GL_MAP_READ_BIT);
    if (mapped) {
        for (int s = 0; s < SAMPLES; ++s) {
            if (mapped[sample_idx[s]] != sample_val[s]) {
                mismatches++;
            }
        }
        if (!glUnmapBuffer(GL_SHADER_STORAGE_BUFFER)) {
            mismatches = -1;
        }
    } else {
        mismatches = -1;
    }

    GLenum rst = check_gpu_reset();
    double total_gb = (double)passes * (2.0 * (double)bytes) / 1e9;
    double gbps = elapsed > 0.0 ? total_gb / elapsed : 0.0;
    int valid = (mismatches == 0 && rst == GL_NO_ERROR && passes >= 2);
    const char *renderer = (const char *)glGetString(GL_RENDERER);

    printf("{\"ok\":%s,\"mode\":\"vram\",\"valid\":%s,\"gpu_reset\":%s,\"mismatches\":%d,\"elapsed_s\":%.3f,\"passes\":%llu,\"score\":%.2f,\"unit\":\"GB/s\",\"renderer\":\"%s\"}\n",
           valid ? "true" : "false",
           valid ? "true" : "false",
           (rst != GL_NO_ERROR || mapped == NULL) ? "true" : "false",
           mismatches,
           elapsed,
           (unsigned long long)passes,
           gbps,
           renderer ? renderer : "unknown");

    glDeleteBuffers(2, bufs);
    glDeleteProgram(prog);
    return valid ? 0 : 5;
}

int main(int argc, char **argv) {
    const char *mode = "compute";
    double seconds = 4.0;
    uint32_t workgroups = 4096;
    uint32_t iters = 2048;
    uint32_t mb = 128;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) {
            mode = argv[++i];
        } else if (strcmp(argv[i], "--seconds") == 0 && i + 1 < argc) {
            seconds = atof(argv[++i]);
        } else if (strcmp(argv[i], "--workgroups") == 0 && i + 1 < argc) {
            workgroups = (uint32_t)atoi(argv[++i]);
        } else if (strcmp(argv[i], "--iters") == 0 && i + 1 < argc) {
            iters = (uint32_t)atoi(argv[++i]);
        } else if (strcmp(argv[i], "--mb") == 0 && i + 1 < argc) {
            mb = (uint32_t)atoi(argv[++i]);
        }
    }

    EGLContext ctx = EGL_NO_CONTEXT;
    EGLDisplay dpy = init_headless_egl(&ctx);
    if (dpy == EGL_NO_DISPLAY) {
        printf("{\"ok\":false,\"mode\":\"%s\",\"gpu_reset\":true,\"error\":\"egl_init_failed\"}\n", mode);
        return 1;
    }

    int rc = 0;
    if (strcmp(mode, "vram") == 0) {
        rc = run_vram_stress(seconds, mb);
    } else {
        rc = run_compute_stress(seconds, workgroups, iters);
    }

    eglMakeCurrent(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroyContext(dpy, ctx);
    eglTerminate(dpy);
    return rc;
}
