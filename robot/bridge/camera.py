"""相机: 左 / 头 / 右 三路 -> H.264 编码 -> 回调广播 fMP4 分片。

为什么用 video_stream 而不是 get_*_image:
  单张取图每次 RPC 要 150~190ms, 循环最多 ~5fps。SDK 提供流式接口
  (head: get_rgb_video_stream, 左右: get_video_stream), 按相机原生帧率推送,
  拿不到流时退回单张轮询。
"""
from __future__ import annotations

import threading
import time

from . import config
from .h264 import H264Encoder


class CameraMixin:

    # (逻辑名, SDK 属性, 单张方法, 流方法)
    CAMS = (("left", "left_arm_camera", "get_raw_image", "get_video_stream"),
            ("head", "head_camera", "get_rgb_image", "get_rgb_video_stream"),
            ("right", "right_arm_camera", "get_raw_image", "get_video_stream"))

    def cam_loop(self, on_frame):
        cams = []
        for name, attr, img_m, stream_m in self.CAMS:
            cam = getattr(self.r, attr, None)
            if cam is None:
                print("  [cam] 跳过 %s (%s 不存在)" % (name, attr), flush=True)
                continue
            cams.append((name, cam, img_m, stream_m))
        print("  [cam] 可用相机: %s"
              % (", ".join(name for name, *_ in cams) or "无"), flush=True)
        if not cams:
            return

        threads = []
        for name, cam, img_m, stream_m in cams:
            t = threading.Thread(target=self._cam_one,
                                 args=(name, cam, img_m, stream_m, on_frame),
                                 daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()

    def _make_enc(self, name, on_frame):
        head = (name == "head")
        return H264Encoder(
            width=config.CAM_W if head else config.CAM_W_ARM,
            bitrate=config.CAM_BITRATE if head else config.CAM_BITRATE_ARM,
            gop=config.CAM_GOP,
            # CAM_FRAG_MS 已经是毫秒, 直接传 (mp4mux 的 fragment-duration 单位是 ms)
            frag_ms=config.CAM_FRAG_MS,
            on_chunk=(lambda cam: lambda data: on_frame(cam, data))(name),
        )

    def _cam_one(self, name, cam, img_m, stream_m, on_frame):
        enc = None
        key = None
        n = 0
        t0 = time.time()
        stream = None
        last_push = 0.0
        use_stream = True

        while self.running:
            head = (name == "head")
            k = (config.CAM_W if head else config.CAM_W_ARM,
                 config.CAM_BITRATE if head else config.CAM_BITRATE_ARM,
                 config.CAM_GOP, config.CAM_FRAG_MS)
            if k != key:
                key = k
                if enc is not None:
                    enc.close()
                try:
                    enc = self._make_enc(name, on_frame)
                    print("  [cam] %s 编码器: %s 宽 %d"
                          % (name, enc.enc_name, k[0]), flush=True)
                except Exception as exc:
                    print("  [cam] %s 编码器创建失败: %s" % (name, exc), flush=True)
                    enc = None
                    time.sleep(1.0)
                    continue

            raw = None
            # ---- 优先流式 ----
            if use_stream:
                if stream is None:
                    try:
                        stream = getattr(cam, stream_m)()
                    except Exception as exc:
                        print("  [cam] %s 流不可用(%s), 退回单张"
                              % (name, exc), flush=True)
                        use_stream = False
                if stream is not None:
                    try:
                        img = next(stream)
                        raw = bytes(img.data)
                    except StopIteration:
                        stream = None
                    except Exception as exc:
                        print("  [cam] %s 流异常(%s), 重开" % (name, exc), flush=True)
                        stream = None
                        time.sleep(0.3)

            if raw is None and not use_stream:
                # ---- 单张兜底 ----
                try:
                    img = getattr(cam, img_m)()
                    raw = bytes(img.data)
                except Exception as exc:
                    print("  [cam:%s] %s: %s" % (name, type(exc).__name__, exc),
                          flush=True)
                    time.sleep(0.2)

            if raw:
                # 预览帧率: CAM_FPS>=29 时完全不限速 (30fps 是相机原生, 按时间戳
                # 丢帧会被抖动误判); 只有用户主动把预览帧率调低时才按墙钟间隔
                # 丢帧。只影响预览流, 不影响官方 MCAP 录包 (录包走话题原生频率)。
                target = max(config.CAM_FPS, 1)
                gate = 0.0 if target >= 29 else 0.90 / target
                now_t = time.time()
                if gate <= 0.0 or now_t - last_push >= gate:
                    if enc is not None:
                        enc.push(raw)
                        n += 1
                        last_push = now_t

            el = time.time() - t0
            if el >= 5.0:
                kbps = (enc.bytes * 8 / el / 1000) if enc is not None else 0
                print("  [cam] %s %.1ffps %.0fkbps %s"
                      % (name, n / el, kbps, "stream" if use_stream else "poll"),
                      flush=True)
                if enc is not None:
                    enc.bytes = 0
                n = 0
                t0 = time.time()

            # 单张兜底才需要 sleep; 流式由 next() 自己阻塞
            if raw is None and not use_stream:
                time.sleep(0.01)

        if enc is not None:
            enc.close()
