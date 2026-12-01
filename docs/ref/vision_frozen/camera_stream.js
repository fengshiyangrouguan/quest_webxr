/**
 * 相机流客户端 —— 与渲染方式解耦。
 *
 *   RosBridgeClient : 一条 WebSocket 复用所有话题, 自动重连
 *   CameraStream    : 订阅 sensor_msgs/CompressedImage, base64 -> ImageBitmap
 *   MockCameraSource: 本地合成 JPEG 帧, 用于没有机器人时验证整条链路
 *
 * 2D 页面 (cams.html) 和 WebXR 页面共用同一套, 只是渲染目标不同。
 */

const DEFAULTS = {
  throttle: 66,      // ms, 66 ≈ 15fps
  queueLength: 1,    // 只要最新帧
  reconnectMs: 1500,
};

// ---------------------------------------------------------------- rosbridge

export class RosBridgeClient {
  constructor(url, { onStatus = null } = {}) {
    this.url = url;
    this.onStatus = onStatus;
    this.ws = null;
    this.subs = new Map();      // topic -> Set<handler>
    this.ready = false;
    this.closedByUser = false;
    this.attempts = 0;
    this._connect();
  }

  _connect() {
    if (this.closedByUser) return;
    let ws;
    try {
      ws = new WebSocket(this.url);
    } catch (e) {
      this._fail(`构造 WebSocket 失败: ${e.message}`);
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      this.ready = true;
      this.attempts = 0;
      this._emit("open");
      // 重连后把所有已注册话题重新订阅一遍
      for (const [topic, meta] of this.subs) this._sendSubscribe(topic, meta);
    };

    ws.onclose = () => {
      this.ready = false;
      this._emit("close");
      if (!this.closedByUser) {
        this.attempts++;
        const wait = Math.min(5000, DEFAULTS.reconnectMs * this.attempts);
        setTimeout(() => this._connect(), wait);
      }
    };

    ws.onerror = () => this._emit("error");

    ws.onmessage = (ev) => {
      let m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.op !== "publish") return;
      const set = this.subs.get(m.topic);
      if (!set) return;
      for (const fn of set.handlers) {
        try { fn(m.msg); } catch (e) { /* 单个处理器异常不影响其它 */ }
      }
    };
  }

  _emit(kind) {
    if (typeof this.onStatus === "function") {
      try { this.onStatus(kind, this.url); } catch (e) { /* ignore */ }
    }
  }

  _fail(msg) {
    this._emit("error", msg);
  }

  _sendSubscribe(topic, meta) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({
      op: "subscribe",
      id: `sub_${topic}`,
      topic,
      throttle_rate: meta.throttle,
      queue_length: meta.queueLength,
    }));
  }

  /** 订阅话题; 返回取消函数。 */
  subscribe(topic, handler, { throttle = DEFAULTS.throttle, queueLength = DEFAULTS.queueLength } = {}) {
    let entry = this.subs.get(topic);
    if (!entry) {
      entry = { handlers: new Set(), throttle, queueLength };
      this.subs.set(topic, entry);
      this._sendSubscribe(topic, entry);
    }
    entry.handlers.add(handler);
    return () => {
      const e = this.subs.get(topic);
      if (!e) return;
      e.handlers.delete(handler);
      if (e.handlers.size === 0) {
        this.subs.delete(topic);
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          this.ws.send(JSON.stringify({ op: "unsubscribe", topic }));
        }
      }
    };
  }

  publish(topic, msg) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify({ op: "publish", topic, msg }));
    return true;
  }

  close() {
    this.closedByUser = true;
    try { this.ws?.close(); } catch (e) { /* ignore */ }
  }
}

// ---------------------------------------------------------------- 解码

function b64ToBlob(b64) {
  // 优先用原生 base64 解码 (Chrome 130+), 比逐字符循环快一个量级
  if (typeof Uint8Array.fromBase64 === "function") {
    try {
      const bytes = Uint8Array.fromBase64(b64);
      return new Blob([bytes], { type: "image/jpeg" });
    } catch (e) { /* 回退 */ }
  }
  const bin = atob(b64);
  const n = bin.length;
  const bytes = new Uint8Array(n);
  for (let i = 0; i < n; i++) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type: "image/jpeg" });
}

/** base64 JPEG -> ImageBitmap（不可用时回退到 Image） */
export async function decodeJpegB64(b64) {
  const blob = b64ToBlob(b64);
  if (typeof createImageBitmap === "function") {
    try { return await createImageBitmap(blob); } catch (e) { /* 回退 */ }
  }
  const url = URL.createObjectURL(blob);
  try {
    const img = new Image();
    await new Promise((res, rej) => {
      img.onload = res;
      img.onerror = () => rej(new Error("Image 解码失败"));
      img.src = url;
    });
    return img;   // HTMLImageElement, 同样可 drawImage
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

// ---------------------------------------------------------------- 流

export class CameraStream {
  constructor(client, topic, { throttle = DEFAULTS.throttle, label = "" } = {}) {
    this.client = client;
    this.topic = topic;
    this.label = label || topic;
    this.throttle = throttle;
    this.handlers = new Set();
    this.busy = false;
    this.unsubscribe = null;

    this.frames = 0;
    this.bytes = 0;
    this.dropped = 0;
    this.decodeErrors = 0;
    this.lastAt = 0;
    this.fps = 0;
    this.kbps = 0;
    this.width = 0;
    this.height = 0;
    // 解码耗时 (指数滑动平均 + 峰值), 用于判断能否再提速
    this.decodeMs = 0;
    this.decodePeak = 0;
    this._winStart = performance.now();
    this._winFrames = 0;
    this._winBytes = 0;
    this._winDecode = 0;
    this._peaks = [];
  }

  start() {
    this.unsubscribe = this.client.subscribe(this.topic, (msg) => this._onMessage(msg), {
      throttle: this.throttle,
    });
    return this;
  }

  stop() {
    this.unsubscribe?.();
    this.unsubscribe = null;
  }

  /** 运行时改订阅节流(ms): 退订后按新节流重订。 */
  setThrottle(ms) {
    this.stop();
    this.throttle = ms;
    this.start();
  }

  onFrame(cb) {
    this.handlers.add(cb);
    return () => this.handlers.delete(cb);
  }

  async _onMessage(msg) {
    const data = msg && msg.data;
    if (typeof data !== "string") return;

    // 解码跟不上时丢帧, 绝不排队 —— 遥操作要的是最新画面
    if (this.busy) { this.dropped++; return; }
    this.busy = true;

    const approxBytes = Math.floor(data.length * 0.75);
    const t0 = performance.now();
    try {
      const bmp = await decodeJpegB64(data);
      const cost = performance.now() - t0;
      this.frames++;
      this.bytes += approxBytes;
      this._winFrames++;
      this._winBytes += approxBytes;
      this._winDecode += cost;
      this._peaks.push(cost);
      if (this._peaks.length > 30) this._peaks.shift();
      this.lastAt = performance.now();
      const w = bmp.width || bmp.naturalWidth || 0;
      const h = bmp.height || bmp.naturalHeight || 0;
      this.width = w; this.height = h;
      for (const fn of this.handlers) {
        try { fn(bmp, { bytes: approxBytes, format: msg.format }); } catch (e) { /* ignore */ }
      }
      bmp.close?.();
    } catch (e) {
      this.decodeErrors++;
    } finally {
      this.busy = false;
    }
  }

  /** 每 500ms 调用一次即可。 */
  sampleStats() {
    const now = performance.now();
    const dt = (now - this._winStart) / 1000;
    if (dt >= 0.5) {
      this.fps = this._winFrames / dt;
      this.kbps = (this._winBytes * 8) / dt / 1000;
      const avg = this._winFrames ? this._winDecode / this._winFrames : 0;
      this.decodeMs = this.decodeMs ? this.decodeMs * 0.5 + avg * 0.5 : avg;
      this.decodePeak = this._peaks.length ? Math.max(...this._peaks) : 0;
      this._winStart = now;
      this._winFrames = 0;
      this._winBytes = 0;
      this._winDecode = 0;
      this._peaks.length = 0;
    }
  }

  /** 建议的目标帧率: 解码占空比 > 55% 就该降频 */
  get decodeDuty() {
    return this.fps && this.decodeMs ? (this.decodeMs * this.fps) / 1000 : 0;
  }

  get stats() {
    return {
      label: this.label,
      topic: this.topic,
      frames: this.frames,
      fps: +this.fps.toFixed(1),
      kbps: +this.kbps.toFixed(0),
      dropped: this.dropped,
      decodeErrors: this.decodeErrors,
      decodeMs: +this.decodeMs.toFixed(2),
      decodePeak: +this.decodePeak.toFixed(1),
      decodeDuty: +this.decodeDuty.toFixed(2),
      size: this.width ? `${this.width}x${this.height}` : "-",
      stale: this.lastAt ? Math.round(performance.now() - this.lastAt) : null,
    };
  }
}

// ---------------------------------------------------------------- 本地 mock

/**
 * 合成 JPEG 帧源: 用 canvas 画图 -> toBlob -> 解码 -> 回调。
 * 走的是和真实流完全相同的解码/渲染路径, 用于无机器人时验证。
 */
export class MockCameraSource {
  constructor({ label = "mock", width = 1280, height = 720, fps = 15, hue = 200 } = {}) {
    this.label = label;
    this.width = width;
    this.height = height;
    this.interval = 1000 / fps;
    this.hue = hue;
    this.handlers = new Set();
    this.timer = null;
    this.t0 = performance.now();
    this.n = 0;
    this.frames = 0;
    this.dropped = 0;
    this.fps = fps;
    this.kbps = 0;
    this.lastBytes = 0;

    this.canvas = document.createElement("canvas");
    this.canvas.width = width;
    this.canvas.height = height;
    this.ctx = this.canvas.getContext("2d");
  }

  start() {
    const loop = () => {
      this.timer = setTimeout(loop, this.interval);
      this._render();
    };
    loop();
    return this;
  }

  stop() { clearTimeout(this.timer); this.timer = null; }

  onFrame(cb) { this.handlers.add(cb); return () => this.handlers.delete(cb); }

  _render() {
    const t = (performance.now() - this.t0) / 1000;
    const { ctx, width: w, height: h } = this;
    const g = ctx.createLinearGradient(0, 0, w, h);
    g.addColorStop(0, `hsl(${this.hue}, 45%, 12%)`);
    g.addColorStop(1, `hsl(${(this.hue + 60) % 360}, 55%, 26%)`);
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, w, h);

    // 移动的十字与圆, 便于肉眼判断是否卡顿
    const cx = w / 2 + Math.cos(t * 1.6) * w * 0.25;
    const cy = h / 2 + Math.sin(t * 1.6) * h * 0.25;
    ctx.strokeStyle = "rgba(255,255,255,0.85)";
    ctx.lineWidth = Math.max(2, w / 400);
    ctx.beginPath();
    ctx.arc(cx, cy, Math.min(w, h) * 0.13, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(w / 2 - 40, h / 2); ctx.lineTo(w / 2 + 40, h / 2);
    ctx.moveTo(w / 2, h / 2 - 40); ctx.lineTo(w / 2, h / 2 + 40);
    ctx.stroke();

    // 不写任何文字: mock 标识由页面左下状态行统一显示, 避免与 HUD 重叠
    ctx.strokeStyle = "rgba(255,255,255,0.22)";
    ctx.lineWidth = Math.max(1, w / 900);
    ctx.strokeRect(w * 0.5 - 1, h * 0.5 - 1, 2, 2);

    this.n++;
    this.canvas.toBlob(async (blob) => {
      if (!blob) return;
      try {
        const bmp = await createImageBitmap(blob);
        this.frames++;
        this.lastBytes = blob.size;
        for (const fn of this.handlers) {
          try { fn(bmp, { bytes: blob.size, format: "jpeg" }); } catch (e) { /* ignore */ }
        }
        bmp.close?.();
      } catch (e) { this.dropped++; }
    }, "image/jpeg", 0.72);
  }

  sampleStats() { /* fps/kbps 固定, 由调用方读取 */ }

  get stats() {
    return {
      label: this.label,
      topic: "(mock)",
      frames: this.frames,
      fps: this.fps,
      kbps: Math.round(this.lastBytes * 8 * this.fps / 1000),
      dropped: this.dropped,
      decodeErrors: 0,
      size: `${this.width}x${this.height}`,
      stale: null,
    };
  }
}
