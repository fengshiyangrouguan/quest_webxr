/* 假 WebXR 设备: 让 xr.html 的 render() 在普通浏览器里跑起来, 用于验证
   相机面板到底有没有被画出来。
 *
 * 它不是"重写渲染逻辑", 而是把 navigator.xr / XRWebGLLayer / XRFrame 换成
 * 最小可用替身, 让页面自带的 enterVR() -> onFrame() -> render() 原样执行,
 * 然后把真实的 WebGL 像素读回来。这样验证的是【真代码】, 不是复制品。
 *
 * 注入方式: CDP Page.addScriptToEvaluateOnNewDocument, 必须早于页面脚本。
 */
(() => {
  const W = 2048, H = 2048;   // 接近 Quest 3 单眼渲染尺寸: 1 纹理像素 ≈ 1 显示像素
  const cap = { gl: null, frames: 0, cb: null, err: "" };

  const ident = () => new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);

  function persp(fovy, aspect, near, far) {
    const f = 1 / Math.tan(fovy / 2);
    return new Float32Array([
      f / aspect, 0, 0, 0,
      0, f, 0, 0,
      0, 0, (far + near) / (near - far), -1,
      0, 0, (2 * far * near) / (near - far), 0,
    ]);
  }

  // 观察者在原点, 看向 -Z, 90°x90° 视野
  const xform = () => ({ matrix: ident(), inverse: { matrix: ident() } });
  const viewer = {
    transform: xform(),
    views: [{ eye: "none", projectionMatrix: persp(Math.PI / 2, 1, 0.05, 100), transform: xform() }],
  };

  // 手柄空间: window.__xrGrip = true 时给一只"左手在握持"的假手柄,
  // 用来验证 HUD 上"锁定"状态与手柄方块。默认不给, 免得干扰相机验证。
  const SPACES = { left: { _side: "left" }, right: { _side: "right" } };
  function poseFor(side) {
    const off = side === "left" ? -0.34 : 0.34;
    return {
      transform: {
        matrix: ident(),
        position: { x: off, y: 0.85, z: -0.5 },
        orientation: { x: 0, y: 0, z: 0, w: 1 },
      },
    };
  }

  const frame = {
    getViewerPose: () => viewer,
    getPose: (space) => (window.__xrGrip && space && space._side
      ? poseFor(space._side) : null),
  };

  const mkSrc = (side, grip) => ({
    handedness: side,
    gripSpace: SPACES[side],
    targetRaySpace: SPACES[side],
    profiles: ["generic-trigger-squeeze-touchpad-thumbstick"],
    gamepad: {
      mapping: "xr-standard",
      axes: [0, 0, 0, 0],
      buttons: [
        { value: window.__xrTrig ? 1 : 0, pressed: !!window.__xrTrig },  // [0] 扳机
        { value: grip, pressed: grip > 0.5 },                            // [1] 握持
        { value: 0, pressed: false },                                    // [2]
        { value: 0, pressed: false },                                    // [3] 摇杆按压
        { value: window.__xrX ? 1 : 0, pressed: !!window.__xrX },        // [4] X / A
        { value: window.__xrB ? 1 : 0, pressed: !!window.__xrB },        // [5] Y / B
      ],
    },
  });

  const session = {
    environmentBlendMode: "opaque",
    updateRenderState() {},
    addEventListener() {},
    removeEventListener() {},
    async requestReferenceSpace() { return { kind: "local-floor" }; },
    async end() {},
    requestAnimationFrame(cb) { cap.cb = cb; return 1; },
    cancelAnimationFrame() {},
  };
  // 只有在 __xrGrip 打开时才给输入源, 否则纯渲染
  Object.defineProperty(session, "inputSources", {
    get() {
      return window.__xrGrip ? [mkSrc("left", 1), mkSrc("right", 0)] : [];
    },
  });

  class FakeLayer {
    constructor(sess, gl) {
      cap.gl = gl;
      // XR 合成器会按头显分辨率改 canvas 尺寸; 这里我们手动定成方形好读像素
      gl.canvas.width = W;
      gl.canvas.height = H;
      this.framebuffer = null;          // 默认帧缓冲
      this.framebufferWidth = W;
      this.framebufferHeight = H;
      this.ignoreDepthValues = false;
    }
    getViewport() { return { x: 0, y: 0, width: W, height: H }; }
  }
  Object.defineProperty(window, "XRWebGLLayer", { value: FakeLayer, configurable: true });

  // makeXRCompatible: 原生实现在没有真头显时会抛 InvalidStateError, 必须无条件覆盖
  for (const p of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (p) p.prototype.makeXRCompatible = async function () { return this; };
  }

  const fakeXR = {
    async isSessionSupported() { return true; },
    async requestSession() { return session; },
    addEventListener() {},
  };
  Object.defineProperty(navigator, "xr", { value: fakeXR, configurable: true });

  // 读回默认帧缓冲 (WebGL 原点在左下, canvas 在上 -> 翻转 Y)
  function grab() {
    const gl = cap.gl;
    if (!gl) return null;
    const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
    const buf = new Uint8Array(w * h * 4);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    const cv = document.createElement("canvas");
    cv.width = w; cv.height = h;
    const c2 = cv.getContext("2d");
    const img = c2.createImageData(w, h);
    for (let y = 0; y < h; y++) {
      const s = (h - 1 - y) * w * 4, d = y * w * 4;
      img.data.set(buf.subarray(s, s + w * 4), d);
    }
    c2.putImageData(img, 0, 0);
    return cv.toDataURL("image/png");
  }

  // 页面用 session.requestAnimationFrame 注册下一帧; 我们按 60Hz 驱动它。
  // 每次都先跑页面的 render(), 再(按需)同步读像素 —— 读的是刚画完的画面。
  const loop = () => {
    if (cap.cb) {
      const cb = cap.cb;
      cap.cb = null;
      try {
        cb(performance.now(), frame);
        cap.frames++;
      } catch (e) {
        cap.err = String((e && e.stack) || e);
      }
      if (window.__xrWant) {
        window.__xrWant = false;
        try { window.__xrShot = grab(); } catch (e) { cap.err = "grab: " + e; }
      }
    }
    if (cap.frames < 3000) setTimeout(loop, 16);
  };

  window.__xrStats = () => ({
    frames: cap.frames, hasGl: !!cap.gl, err: cap.err,
    w: cap.gl ? cap.gl.drawingBufferWidth : 0,
    h: cap.gl ? cap.gl.drawingBufferHeight : 0,
  });
  setTimeout(loop, 16);
})();
