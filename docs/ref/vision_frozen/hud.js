/**
 * 轻量平显 (HUD) —— 数采优先, 只保留一点战斗机风格。
 *
 * 保留:
 *   顶部 航向带 (贴近屏幕上沿)
 *   中央 小十字 + 地平线 (随 pitch 平移 / roll 旋转) + 端点短刻线
 *   底部 单行四项关键数据: SPD / HDG / LIFT / PITCH
 *
 * 去掉: 坡度弧、俯仰梯数字、飞行路径标记、瞄准圈、数据块冗余字段。
 *
 * 用法:
 *   const hud = new Hud(document.body);
 *   hud.update({ heading, pitch, roll, speed, lift });
 */

const NS = "http://www.w3.org/2000/svg";
const DEG = Math.PI / 180;

function el(tag, attrs = {}, parent = null) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}

export class Hud {
  constructor(container = document.body) {
    this.svg = el("svg", {
      id: "hud-svg",
      style: "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:5;" +
             "filter:drop-shadow(0 0 2px rgba(0,0,0,0.85)) drop-shadow(0 0 5px rgba(0,0,0,0.45))",
    });
    container.appendChild(this.svg);

    this.g = el("g", {}, this.svg);
    this.layerTape = el("g", {}, this.g);
    this.layerAttitude = el("g", {}, this.g);
    this.layerCenter = el("g", {}, this.g);
    this.layerData = el("g", {}, this.g);

    // defs 只建一次, resize 只更新几何
    this.defs = el("defs", {}, this.svg);
    const cp = el("clipPath", { id: "attClip", clipPathUnits: "userSpaceOnUse" }, this.defs);
    this.clipRect = el("rect", { x: 0, y: 0, width: 10, height: 10 }, cp);

    this.w = 0;
    this.h = 0;
    this.state = { heading: 0, pitch: 0, roll: 0, speed: 0, lift: 0 };

    this._onResize = () => this.resize();
    window.addEventListener("resize", this._onResize);
    this.resize();
  }

  resize() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    if (w === this.w && h === this.h) return;
    this.w = w;
    this.h = h;
    this.svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    this._build();
  }

  _build() {
    const { w, h } = this;
    for (const l of [this.layerTape, this.layerAttitude, this.layerCenter, this.layerData]) {
      while (l.firstChild) l.removeChild(l.firstChild);
    }

    const cx = w / 2;
    const cy = h / 2;
    const hudW = Math.min(w * 0.62, 860);
    this.cx = cx; this.cy = cy; this.hudW = hudW;

    const ink = "rgba(255,255,255,0.88)";
    const dim = "rgba(255,255,255,0.42)";
    const mono = "ui-monospace, SFMono-Regular, Menlo, monospace";

    // ---------------------------------------------------------- 航向带 (贴近上沿)
    const tapeY = Math.max(26, h * 0.052);
    const tapeHalf = Math.min(w * 0.20, 300);
    this.tapeY = tapeY;
    this.tapeHalf = tapeHalf;
    this.tapeSpacing = tapeHalf / 12;      // 每 5°

    this.tape = el("g", { transform: `translate(${cx} ${tapeY})` }, this.layerTape);
    el("line", {
      x1: -tapeHalf, y1: 0, x2: tapeHalf, y2: 0,
      stroke: dim, "stroke-width": 1,
    }, this.tape);

    this.tapeTicks = el("g", {}, this.tape);
    this.tapeLabels = [];
    for (let d = -60; d <= 60; d += 5) {
      const x = (d / 60) * tapeHalf;
      const long = d % 20 === 0;
      el("line", {
        x1: x, y1: 0, x2: x, y2: long ? -7 : -4,
        stroke: long ? ink : dim, "stroke-width": 1,
      }, this.tapeTicks);
      if (long) {
        const t = el("text", {
          x, y: -12, "text-anchor": "middle", "font-size": 9,
          fill: dim, "font-family": mono, "letter-spacing": "0.06em",
        }, this.tapeTicks);
        this.tapeLabels.push({ node: t, d });
      }
    }

    // 当前航向数字框
    this.hdgBox = el("g", { transform: "translate(0 0)" }, this.tape);
    el("path", {
      d: `M -18 0 L -18 16 L 18 16 L 18 0`,
      fill: "rgba(0,0,0,0.28)", stroke: ink, "stroke-width": 1.2,
    }, this.hdgBox);
    this.hdgText = el("text", {
      x: 0, y: 12, "text-anchor": "middle", "font-size": 12.5,
      fill: "rgba(255,255,255,0.96)", "font-family": mono,
      "letter-spacing": "0.06em",
    }, this.hdgBox);

    // ---------------------------------------------------------- 地平线 (裁剪在中央区域)
    const attHalf = hudW * 0.5;
    const attTop = tapeY + 34;
    const attBot = h * 0.74;
    this.clipRect.setAttribute("x", cx - attHalf);
    this.clipRect.setAttribute("y", attTop);
    this.clipRect.setAttribute("width", attHalf * 2);
    this.clipRect.setAttribute("height", Math.max(60, attBot - attTop));

    this.attClip = el("g", { "clip-path": "url(#attClip)" }, this.layerAttitude);
    this.att = el("g", {}, this.attClip);

    const armLen = Math.min(hudW * 0.34, 300);
    this.armLen = armLen;
    this.pxPerDeg = h * 0.0125;

    // 地平线: 中间留缺口
    const gap = 26;
    this.horizon = el("g", {}, this.att);
    el("line", {
      x1: -armLen, y1: 0, x2: -gap, y2: 0,
      stroke: ink, "stroke-width": 1.3,
    }, this.horizon);
    el("line", {
      x1: gap, y1: 0, x2: armLen, y2: 0,
      stroke: ink, "stroke-width": 1.3,
    }, this.horizon);
    // 端点下垂短刻线 (战斗机味的唯一保留)
    el("line", { x1: -armLen, y1: 0, x2: -armLen, y2: 7, stroke: ink, "stroke-width": 1.3 }, this.horizon);
    el("line", { x1: armLen, y1: 0, x2: armLen, y2: 7, stroke: ink, "stroke-width": 1.3 }, this.horizon);
    // 中心小三角
    el("path", {
      d: "M 0 -4 L -4 2 L 4 2 Z", fill: "none", stroke: ink, "stroke-width": 1.1,
    }, this.horizon);

    // ±10/±20 的极短刻线 (必须挂在地平线组内, 才能跟着 pitch/roll 一起变)
    for (const d of [-20, -10, 10, 20]) {
      const y = -d * this.pxPerDeg;
      const len = Math.abs(d) === 10 ? 26 : 16;
      el("line", {
        x1: -armLen, y1: y, x2: -armLen + len, y2: y,
        stroke: "rgba(255,255,255,0.62)", "stroke-width": 1,
      }, this.horizon);
      el("line", {
        x1: armLen - len, y1: y, x2: armLen, y2: y,
        stroke: "rgba(255,255,255,0.62)", "stroke-width": 1,
      }, this.horizon);
    }

    // ---------------------------------------------------------- 中央十字
    this.centerMark = el("g", { transform: `translate(${cx} ${cy})` }, this.layerCenter);
    el("path", {
      d: "M -11 0 L -3 0 M 3 0 L 11 0 M 0 -11 L 0 -3 M 0 3 L 0 11",
      fill: "none", stroke: "rgba(255,255,255,0.9)", "stroke-width": 1.2,
    }, this.centerMark);
    el("circle", {
      cx: 0, cy: 0, r: 1.6, fill: "rgba(255,255,255,0.85)",
    }, this.centerMark);

    // ---------------------------------------------------------- 底部单行数据
    const rowY = h - Math.max(28, h * 0.05);
    this.row = el("g", { transform: `translate(${cx} ${rowY})` }, this.layerData);
    const span = Math.min(w * 0.24, 330);
    this.fields = [];
    const defs = [
      ["SPD", "m/s", -1.5],
      ["HDG", "°", -0.5],
      ["LIFT", "m", 0.5],
      ["PITCH", "°", 1.5],
    ];
    for (const [label, unit, k] of defs) {
      const x = k * span * 0.66;
      const gl = el("g", { transform: `translate(${x} 0)` }, this.row);
      const lt = el("text", {
        x: 0, y: -12, "text-anchor": "middle", "font-size": 8.5,
        fill: dim, "font-family": mono, "letter-spacing": "0.16em",
      }, gl);
      lt.textContent = label;
      const vt = el("text", {
        x: 0, y: 6, "text-anchor": "middle", "font-size": 15,
        fill: "rgba(255,255,255,0.95)", "font-family": mono,
      }, gl);
      const ut = el("text", {
        x: 0, y: 19, "text-anchor": "middle", "font-size": 8,
        fill: dim, "font-family": mono,
      }, gl);
      ut.textContent = unit;
      this.fields.push({ key: label, value: vt });
    }
  }

  update(s) {
    Object.assign(this.state, s || {});
    const st = this.state;
    const { cx, cy } = this;
    const mono = "ui-monospace, SFMono-Regular, Menlo, monospace";

    // 航向带
    const heading = ((st.heading % 360) + 360) % 360;
    const base = Math.floor(heading / 5) * 5;
    const frac = (heading - base) / 5;
    this.tapeTicks.setAttribute("transform", `translate(${-frac * this.tapeSpacing} 0)`);
    for (const item of this.tapeLabels) {
      const v = ((base + item.d) % 360 + 360) % 360;
      item.node.textContent = String(Math.round(v)).padStart(3, "0");
    }
    this.hdgText.textContent = String(Math.round(heading)).padStart(3, "0");

    // 地平线: pitch 平移 + roll 旋转
    this.horizon.setAttribute(
      "transform",
      `translate(${cx} ${cy + st.pitch * this.pxPerDeg}) rotate(${-st.roll})`
    );
    this.att.setAttribute("opacity", "1");

    // 底部数据
    const fmt = {
      SPD: st.speed.toFixed(2),
      HDG: String(Math.round(heading)).padStart(3, "0"),
      LIFT: st.lift.toFixed(2),
      PITCH: (st.pitch >= 0 ? "+" : "") + st.pitch.toFixed(1),
    };
    for (const f of this.fields) {
      const v = fmt[f.key];
      if (f.value.textContent !== v) f.value.textContent = v;
    }
  }

  dispose() {
    window.removeEventListener("resize", this._onResize);
    this.svg.remove();
  }
}
