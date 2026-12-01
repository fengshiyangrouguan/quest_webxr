"""H.264 编码：GStreamer (vah264enc 硬编优先, x264enc 兜底) -> fMP4 chunks。

    JPEG 帧 --appsrc--> jpegdec -> videoconvert -> videoscale -> vah264enc
            -> h264parse -> mp4mux(fragment) -> appsink --chunk--> 回调

输出是 fragmented MP4 (ftyp/moov 起始段 + moof/mdat 分片)，
浏览器用 MSE 的 SourceBuffer('video/mp4; codecs="avc1.xxxxxx"') 直接播。
"""
from __future__ import annotations

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

Gst.init(None)

_PIPE = (
    "appsrc name=src is-live=true do-timestamp=true format=time "
    "caps=image/jpeg ! jpegdec ! videoconvert ! videoscale ! "
    "video/x-raw,width={width} ! {enc} ! h264parse ! "
    "mp4mux fragment-duration={frag} ! "
    "appsink name=sink emit-signals=true max-buffers=0 sync=false"
)

# 注意 fragment-duration 的单位是【毫秒】(gst-inspect mp4mux 的说明:
# "Fragment durations in ms"). 早期这里按纳秒算, 传了 100_000_000 ->
# muxer 实际上不再按时间切, 只在关键帧切; GOP=30 @30fps = 1 秒一片,
# 整秒的帧要收齐才吐出来, 头显里就是 ~1~2s 的画面延迟。

_ENC_HW = "vah264enc bitrate={br} key-int-max={gop} target-usage=7"
_ENC_SW = "x264enc tune=zerolatency speed-preset=ultrafast bitrate={br} key-int-max={gop}"


class H264Encoder:
    """一个相机一个实例；on_chunk(fmp4_bytes) 在 GStreamer 流线程里被调用。"""

    def __init__(self, width, bitrate, gop, frag_ms, on_chunk):
        self.on_chunk = on_chunk
        self.enc_name = "?"
        self.chunks = 0
        self.bytes = 0
        self.pipe = None
        self.src = None
        self._errors = []
        last = None
        for enc in (_ENC_HW, _ENC_SW):
            try:
                pipe = Gst.parse_launch(_PIPE.format(
                    width=int(width),
                    enc=enc.format(br=int(bitrate), gop=int(gop)),
                    frag=max(1, int(frag_ms)),  # 毫秒! 见上方说明 (0 会关掉分片)
                ))
            except Exception as exc:      # 缺 element / 参数不对
                last = exc
                continue
            sink = pipe.get_by_name("sink")
            sink.connect("new-sample", self._on_sample)
            pipe.set_state(Gst.State.PLAYING)
            self.pipe = pipe
            self.src = pipe.get_by_name("src")
            self.enc_name = enc.split()[0]
            break
        if self.pipe is None:
            raise RuntimeError("没有可用的 H.264 编码器: %s" % last)

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        if buf is None:
            return Gst.FlowReturn.OK
        data = bytes(buf.extract_dup(0, buf.get_size()))
        self.chunks += 1
        self.bytes += len(data)
        try:
            self.on_chunk(data)
        except Exception:
            pass
        return Gst.FlowReturn.OK

    def push(self, jpeg: bytes) -> bool:
        if self.src is None or not jpeg:
            return False
        try:
            buf = Gst.Buffer.new_allocate(None, len(jpeg), None)
            buf.fill(0, jpeg)
            return self.src.emit("push-buffer", buf) == Gst.FlowReturn.OK
        except Exception:
            return False

    def close(self):
        if self.pipe is None:
            return
        try:
            if self.src is not None:
                self.src.emit("end-of-stream")
            self.pipe.set_state(Gst.State.NULL)
        except Exception:
            pass
        self.pipe = None
        self.src = None
