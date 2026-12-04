// 对话页只连接 Pipecat 的 SmallWebRTC：POST/PATCH /api/offer，再用数据通道收 RTVI 文本。
(function () {
  "use strict";

  function pageBotBase() {
    const protocol = location.protocol === "https:" ? "https:" : "http:";
    const host = location.hostname;
    if ((location.protocol === "http:" || location.protocol === "https:") && host) {
      return protocol + "//" + host + ":8104";
    }
    return "http://127.0.0.1:8104";
  }

  const DEFAULT_BASE = pageBotBase();
  const RTVI_VERSION = "2.4.0";

  const connectButton = document.getElementById("connect");
  const micButton = document.getElementById("mic");
  const disconnectButton = document.getElementById("disconnect");
  const composerForm = document.getElementById("composer");
  const textInput = document.getElementById("user-text");
  const sendButton = document.getElementById("send-text");
  const baseInput = document.getElementById("bot-base");
  const statusEl = document.getElementById("status");
  const hintEl = document.getElementById("hint");
  const errorEl = document.getElementById("error");
  const playbackEl = document.getElementById("playback");
  const logEl = document.getElementById("log");
  const emptyEl = document.getElementById("empty");
  const botAudio = document.getElementById("bot-audio");
  const bootEl = document.getElementById("boot");

  if (bootEl) bootEl.textContent = "";

  let active = null;
  let interimTurn = null;
  let assistantTurn = null;
  let heardSpeech = false;

  function setStatus(text) {
    statusEl.textContent = text;
  }

  function setHint(text) {
    hintEl.textContent = text || "";
  }

  function clearError() {
    errorEl.textContent = "";
  }

  function showError(text) {
    errorEl.textContent = text;
    setStatus("连接失败");
    setHint("");
  }

  function setBusy(busy) {
    connectButton.disabled = busy;
    disconnectButton.disabled = !busy && !active;
    baseInput.disabled = busy || !!active;
  }

  function readBase() {
    const raw = (baseInput.value || "").trim().replace(/\/+$/, "");
    if (!raw) {
      throw new PageError("请填写 Pipecat 地址，例如 " + DEFAULT_BASE + "。");
    }
    let url;
    try {
      url = new URL(raw);
    } catch (err) {
      throw new PageError("地址格式不正确。请填写 " + DEFAULT_BASE + "。");
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      throw new PageError("地址必须以 http:// 或 https:// 开头。");
    }
    const path = url.pathname.replace(/\/api\/offer\/?$/, "");
    return url.origin + (path === "/" ? "" : path.replace(/\/+$/, ""));
  }

  function PageError(message) {
    this.name = "PageError";
    this.message = message;
  }
  PageError.prototype = Object.create(Error.prototype);

  function timeoutSignal(ms) {
    if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
      return AbortSignal.timeout(ms);
    }
    const controller = new AbortController();
    setTimeout(function () { controller.abort(); }, ms);
    return controller.signal;
  }

  async function readDetail(response) {
    try {
      const body = await response.json();
      let detail = body.detail || body.error || "";
      if (Array.isArray(detail)) {
        detail = detail.map(function (item) { return item.msg || ""; }).filter(Boolean).join("；");
      }
      if (detail && typeof detail !== "string") detail = JSON.stringify(detail);
      return String(detail || "").replace(/\s+/g, " ").slice(0, 180);
    } catch (err) {
      return "";
    }
  }

  function describeFailure(err) {
    if (err && err.name === "PageError") return err.message;
    const name = err && err.name ? err.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      return "无法打开麦克风：浏览器拒绝了麦克风权限。请允许后再点「打开麦克风」。";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "无法打开麦克风：没有找到可用的麦克风。";
    }
    if (name === "NotReadableError" || name === "TrackStartError") {
      return "无法打开麦克风：设备正被占用或系统不允许读取。";
    }
    if (name === "SecurityError") {
      return "无法打开麦克风：当前页面没有采集权限。请通过 http 打开本页，不要直接打开文件。";
    }
    return "连接失败：" + ((err && err.message) || "未知错误") + "。页面仍可继续使用。";
  }

  function addTurn(role, text, interim) {
    if (emptyEl) emptyEl.remove();
    const turn = document.createElement("article");
    turn.className = "turn " + (role === "你" ? "user" : "assistant") + (interim ? " interim" : "");
    const who = document.createElement("span");
    who.className = "who";
    who.textContent = interim ? role + " · 识别中" : role;
    const body = document.createElement("div");
    body.className = "text";
    body.textContent = text;
    turn.appendChild(who);
    turn.appendChild(body);
    logEl.appendChild(turn);
    turn.scrollIntoView({ block: "nearest" });
    return turn;
  }

  function setTurnText(turn, text, interim) {
    const body = turn.querySelector(".text");
    const who = turn.querySelector(".who");
    if (body) body.textContent = text;
    if (who) who.textContent = interim ? "你 · 识别中" : "你";
    if (interim) turn.classList.add("interim");
    else turn.classList.remove("interim");
  }

  function showUser(text, final) {
    const clean = (text || "").trim();
    if (!clean) {
      if (final && interimTurn) {
        interimTurn.remove();
        interimTurn = null;
      }
      return;
    }
    if (!final) {
      if (!interimTurn) interimTurn = addTurn("你", clean, true);
      else setTurnText(interimTurn, clean, true);
      return;
    }
    if (interimTurn) {
      setTurnText(interimTurn, clean, false);
      interimTurn = null;
      return;
    }
    addTurn("你", clean, false);
  }

  function showSpoken(text) {
    if (!text) return;
    const incoming = text.trim();
    if (!incoming) return;
    if (!assistantTurn) assistantTurn = addTurn("助手", "", false);
    const body = assistantTurn.querySelector(".text");
    const current = body.textContent || "";
    if (!current) {
      body.textContent = incoming;
    } else if (
      current.endsWith(incoming) ||
      (incoming.length >= 8 && current.indexOf(incoming) !== -1)
    ) {
      return;
    } else if (incoming.startsWith(current)) {
      body.textContent = incoming;
    } else {
      body.textContent = current + incoming;
    }
    assistantTurn.scrollIntoView({ block: "nearest" });
  }

  function onRtvi(message) {
    const data = message.data || {};
    switch (message.type) {
      case "bot-ready":
        setComposer(true);
        setStatus(active && active.micOn ? "已连接，麦克风开着" : "已连接，麦克风关着");
        setHint(active && active.micOn
          ? "麦克风已打开。不说时请关掉，避免一直把声音送进去。"
          : "麦克风关着，不会采集。可以打字，需要说话时再打开麦克风。");
        break;
      case "user-started-speaking":
        setHint("正在听你说话");
        break;
      case "user-stopped-speaking":
        setHint("正在识别");
        break;
      case "user-input":
        if (data.input_type === "chat") break;
        showUser(data.text || "", !!data.final);
        break;
      case "bot-llm-started":
        assistantTurn = null;
        setHint("助手正在组织回复");
        break;
      case "bot-llm-text":
        break;
      case "bot-llm-stopped":
        break;
      case "bot-tts-text":
        showSpoken(data.text || "");
        break;
      case "bot-output":
        break;
      case "bot-started-speaking":
      case "bot-tts-started":
        setHint("助手正在说话");
        break;
      case "bot-stopped-speaking":
      case "bot-tts-stopped":
        setHint("可以继续说");
        break;
      case "error":
      case "error-response":
        showError("助手报错：" + (data.error || "未知错误"));
        setStatus(active ? "已连接" : "连接失败");
        break;
      default:
        break;
    }
  }

  function watchRemoteAudio(session, stream) {
    botAudio.srcObject = stream;
    const playPromise = botAudio.play();
    if (playPromise && typeof playPromise.catch === "function") {
      playPromise.catch(function () {
        if (session.closed) return;
        playbackEl.textContent = "浏览器拦住了自动播放。请按下面的播放按钮听助手说话。";
      });
    }
    let ctx = session.audioCtx;
    if (!ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      ctx = new AudioCtx();
      session.audioCtx = ctx;
    }
    ctx.resume().catch(function () {});
    const source = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);
    const samples = new Uint8Array(analyser.fftSize);
    session.levelTimer = setInterval(function () {
      if (session.closed) return;
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (let i = 0; i < samples.length; i += 1) {
        const v = (samples[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / samples.length);
      if (rms > session.maxRms) session.maxRms = rms;
      botAudio.dataset.maxRms = String(session.maxRms.toFixed(4));
      if (rms > 0.03) {
        heardSpeech = true;
        playbackEl.textContent = "正在听到助手语音";
        botAudio.dataset.heard = "1";
      }
    }, 200);
  }

  function teardown(session) {
    if (!session || session.torn) return;
    session.torn = true;
    session.closed = true;
    if (session.timer) clearTimeout(session.timer);
    if (session.levelTimer) clearInterval(session.levelTimer);
    if (session.dc) {
      try { session.dc.close(); } catch (err) { /* 已关闭 */ }
    }
    if (session.pc) {
      try { session.pc.close(); } catch (err) { /* 已关闭 */ }
    }
    if (session.stream) {
      session.stream.getTracks().forEach(function (track) { track.stop(); });
    }
    if (session.audioCtx) {
      session.audioCtx.close().catch(function () {});
    }
    if (botAudio.srcObject) botAudio.srcObject = null;
    stopMicStream(session);
    if (active === session) active = null;
    connectButton.disabled = false;
    disconnectButton.disabled = true;
    baseInput.disabled = false;
    setComposer(false);
    setMicButton(false, false);
  }

  function setMicButton(on, enabled) {
    if (!micButton) return;
    micButton.disabled = !enabled;
    micButton.setAttribute("aria-pressed", on ? "true" : "false");
    micButton.textContent = on ? "关闭麦克风" : "打开麦克风";
  }

  function stopMicStream(session) {
    if (!session || !session.micStream) return;
    session.micStream.getTracks().forEach(function (track) { track.stop(); });
    session.micStream = null;
  }

  async function setMic(on) {
    const session = active;
    if (!session || session.closed || !session.audioSender) {
      showError("请先连接，再用麦克风开关。");
      return;
    }
    if (session.micBusy) return;
    session.micBusy = true;
    if (micButton) micButton.disabled = true;
    try {
      if (on) {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          throw new PageError("这个浏览器不能采集麦克风。");
        }
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
          video: false
        });
        if (session.closed || active !== session) {
          stream.getTracks().forEach(function (track) { track.stop(); });
          return;
        }
        const track = stream.getAudioTracks()[0];
        await session.audioSender.replaceTrack(track);
        stopMicStream(session);
        session.micStream = stream;
        session.micOn = true;
        setStatus("已连接，麦克风开着");
        setHint("麦克风已打开，正在把说话送进去。不说时请关掉，避免一直输入。");
      } else {
        await session.audioSender.replaceTrack(null);
        stopMicStream(session);
        session.micOn = false;
        setStatus("已连接，麦克风关着");
        setHint("麦克风已关闭，上行没有音频。可以继续打字，助手仍用语音回复。");
      }
      clearError();
    } catch (err) {
      session.micOn = false;
      stopMicStream(session);
      if (session.audioSender) {
        try { await session.audioSender.replaceTrack(null); } catch (ignore) { /* 上行保持空 */ }
      }
      showError(describeFailure(err));
      setHint("麦克风没有打开。可以继续打字。");
    } finally {
      session.micBusy = false;
      if (active === session && !session.closed) setMicButton(!!session.micOn, true);
    }
  }

  function setComposer(enabled) {
    if (textInput) textInput.disabled = !enabled;
    if (sendButton) sendButton.disabled = !enabled;
  }

  function sendTypedText() {
    const text = textInput ? textInput.value.trim() : "";
    if (!text) return;
    if (!active || active.closed || !active.dc || active.dc.readyState !== "open") {
      showError("还没连上。请先点「连接」，再用打字或说话。");
      return;
    }
    const id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now());
    active.dc.send(JSON.stringify({
      label: "rtvi-ai",
      type: "send-text",
      id: id,
      data: {
        content: text,
        options: { run_immediately: true, audio_response: true }
      }
    }));
    textInput.value = "";
    showUser(text, true);
    setHint("文字已发送，助手会用语音回复");
    setStatus("已连接");
  }

  function sendClientReady(dc) {
    dc.send(JSON.stringify({
      label: "rtvi-ai",
      type: "client-ready",
      id: (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()),
      data: {
        version: RTVI_VERSION,
        about: { library: "local-dialogue-page", platform: "browser" }
      }
    }));
  }

  function bindDataChannel(session, dc) {
    session.dc = dc;
    dc.onopen = function () {
      if (session.closed) return;
      setComposer(true);
      try { sendClientReady(dc); } catch (err) { showError(describeFailure(err)); }
    };
    dc.onmessage = function (event) {
      if (session.closed || typeof event.data !== "string") return;
      if (event.data.indexOf("ping") === 0) return;
      let message;
      try { message = JSON.parse(event.data); } catch (err) { return; }
      if (!message || typeof message !== "object") return;
      if (message.type === "signalling") {
        const inner = message.message || {};
        if (inner.type === "peerLeft") {
          showError("连接已断开：Pipecat 结束了这次通话。");
          setStatus("已断开");
          teardown(session);
        }
        return;
      }
      if (message.label === "rtvi-ai") onRtvi(message);
    };
  }

  function waitForIce(pc) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise(function (resolve) {
      const timer = setTimeout(finish, 4000);
      function finish() {
        clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", onState);
        resolve();
      }
      function onState() {
        if (pc.iceGatheringState === "complete") finish();
      }
      pc.addEventListener("icegatheringstatechange", onState);
    });
  }

  function waitUntilConnected(session) {
    const pc = session.pc;
    if (pc.connectionState === "connected") return Promise.resolve();
    return new Promise(function (resolve, reject) {
      const timer = setTimeout(function () {
        finish(function () {
          reject(new PageError("连接失败：等待 WebRTC 建立超时。请确认 bot 仍在运行，然后重试。"));
        });
      }, 20000);
      function onChange() {
        if (session.closed) {
          finish(resolve);
          return;
        }
        if (pc.connectionState === "connected") finish(resolve);
        else if (pc.connectionState === "failed" || pc.iceConnectionState === "failed") {
          finish(function () {
            reject(new PageError("连接失败：WebRTC 协商没有成功。请确认 bot 仍在运行，然后重试。"));
          });
        }
      }
      function finish(fn) {
        clearTimeout(timer);
        pc.removeEventListener("connectionstatechange", onChange);
        pc.removeEventListener("iceconnectionstatechange", onChange);
        fn();
      }
      pc.addEventListener("connectionstatechange", onChange);
      pc.addEventListener("iceconnectionstatechange", onChange);
    });
  }

  async function checkHealth(base) {
    let response;
    try {
      response = await fetch(base + "/health", { cache: "no-store", signal: timeoutSignal(5000) });
    } catch (err) {
      const name = err && err.name;
      if (name === "AbortError" || name === "TimeoutError") {
        throw new PageError("连接失败：检查 Pipecat（" + base + "）超时。请确认 bot 已启动。");
      }
      throw new PageError("连接失败：无法访问 Pipecat（" + base + "）。请确认 bot 已在该地址启动，或检查地址是否写错。");
    }
    if (!response.ok) {
      throw new PageError("连接失败：Pipecat 健康检查返回 HTTP " + response.status + "。请确认 bot 已启动。");
    }
  }

  async function postOffer(base, payload) {
    let response;
    try {
      response = await fetch(base + "/api/offer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: timeoutSignal(20000)
      });
    } catch (err) {
      const name = err && err.name;
      if (name === "AbortError" || name === "TimeoutError") {
        throw new PageError("连接失败：向 Pipecat 发送通话请求超时（" + base + "）。请确认 bot 已启动。");
      }
      throw new PageError("连接失败：无法把通话请求送到 Pipecat（" + base + "）。请确认 bot 已启动，或检查地址是否写错。");
    }
    if (!response.ok) {
      const detail = await readDetail(response);
      throw new PageError("连接失败：Pipecat 信令返回 HTTP " + response.status + (detail ? "（" + detail + "）" : "") + "。");
    }
    let answer;
    try {
      answer = await response.json();
    } catch (err) {
      throw new PageError("连接失败：Pipecat 没有返回有效的应答。");
    }
    if (!answer || !answer.sdp || !answer.pc_id) {
      throw new PageError("连接失败：Pipecat 应答里缺少会话描述或会话编号。");
    }
    return answer;
  }

  function candidatePayload(candidate) {
    let line = candidate.candidate || "";
    if (line.indexOf("a=") === 0) line = line.slice(2);
    return {
      candidate: line,
      sdp_mid: candidate.sdpMid || "0",
      sdp_mline_index: candidate.sdpMLineIndex == null ? 0 : candidate.sdpMLineIndex
    };
  }

  async function patchCandidates(base, pcId, candidates, includeEnd) {
    const bodyCandidates = candidates.map(candidatePayload);
    if (includeEnd) {
      bodyCandidates.push({ candidate: "", sdp_mid: "0", sdp_mline_index: 0 });
    }
    if (!bodyCandidates.length) return;
    const body = { pc_id: pcId, candidates: bodyCandidates };
    let response;
    try {
      response = await fetch(base + "/api/offer", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: timeoutSignal(10000)
      });
    } catch (err) {
      throw new PageError("连接失败：无法把网络候选送到 Pipecat（" + base + "）。");
    }
    if (!response.ok) {
      const detail = await readDetail(response);
      throw new PageError("连接失败：提交网络候选失败，HTTP " + response.status + (detail ? "（" + detail + "）" : "") + "。");
    }
  }

  function candidateIp(line) {
    const parts = String(line || "").replace(/^a=/, "").split(" ");
    return parts[4] || "";
  }

  function isHiddenLocal(line) {
    return /\.local$/i.test(candidateIp(line));
  }

  function isRtcpComponent(line) {
    const parts = String(line || "").replace(/^a=/, "").split(" ");
    return parts[0].indexOf("candidate:") === 0 && parts[1] === "2";
  }

  function hasRoutableCandidate(sdp) {
    return String(sdp || "").split(/\r\n|\n/).some(function (line) {
      return line.indexOf("a=candidate:") === 0 && !isHiddenLocal(line);
    });
  }

  function offerSdp(sdp, candidates) {
    const lines = String(sdp || "").replace(/\r\n/g, "\n").split("\n").filter(function (line) {
      return line !== "";
    }).filter(function (line) {
      return !(line.indexOf("a=candidate:") === 0 && (isHiddenLocal(line) || isRtcpComponent(line)));
    }).filter(function (line) {
      return line.indexOf("a=rtcp:") !== 0;
    });
    const extras = [];
    candidates.forEach(function (candidate) {
      let line = candidate.candidate || "";
      if (!line || isHiddenLocal(line) || isRtcpComponent(line)) return;
      if (line.indexOf("a=") === 0) line = line.slice(2);
      const attr = line.indexOf("candidate:") === 0 ? "a=" + line : line;
      if (lines.indexOf(attr) === -1 && extras.indexOf(attr) === -1) extras.push(attr);
    });
    let insertAt = lines.length;
    for (let i = 0; i < lines.length; i += 1) {
      if (lines[i] === "a=end-of-candidates") {
        insertAt = i;
        break;
      }
    }
    if (insertAt === lines.length) {
      let seenMedia = false;
      for (let i = 0; i < lines.length; i += 1) {
        if (lines[i].indexOf("m=") === 0) {
          if (seenMedia) {
            insertAt = i;
            break;
          }
          seenMedia = true;
        }
      }
    }
    const merged = lines.slice(0, insertAt).concat(extras).concat(lines.slice(insertAt));
    return merged.join("\r\n") + "\r\n";
  }

  function preferOpus(transceiver) {
    try {
      if (!window.RTCRtpSender || !RTCRtpSender.getCapabilities || !transceiver.setCodecPreferences) return;
      const caps = RTCRtpSender.getCapabilities("audio");
      if (!caps || !caps.codecs) return;
      const opus = caps.codecs.filter(function (codec) { return /opus/i.test(codec.mimeType); });
      const rest = caps.codecs.filter(function (codec) { return !/opus/i.test(codec.mimeType); });
      if (opus.length) transceiver.setCodecPreferences(opus.concat(rest));
    } catch (err) {
      /* 保持浏览器默认编码 */
    }
  }

  let stunHost = "";

  async function localIceServers() {
    try {
      const response = await fetch("/ice.json", { cache: "no-store" });
      if (response.ok) {
        const body = await response.json();
        const match = body && typeof body.stun === "string" ? /^stun:([^:]+):\d+$/.exec(body.stun) : null;
        if (match) {
          stunHost = match[1];
          return [{ urls: body.stun }];
        }
      }
    } catch (err) {
      /* 后面如果没有可用地址，会给出中文错误 */
    }
    return [];
  }

  function answerForThisHost(sdp) {
    const lines = String(sdp || "").replace(/\r\n/g, "\n").split("\n").filter(function (line) {
      return line !== "";
    });
    let audioPort = "";
    lines.forEach(function (line) {
      if (!audioPort && line.indexOf("m=audio ") === 0) audioPort = line.split(" ")[1] || "";
    });
    if (!audioPort) return sdp;
    const pageHost = location.hostname;
    const udpCandidates = lines.filter(function (line) {
      return line.indexOf("a=candidate:") === 0 && !isRtcpComponent(line);
    });
    const onPageHost = udpCandidates.filter(function (line) {
      return pageHost && candidateIp(line) === pageHost;
    });
    const preferredPort = onPageHost.length ? (onPageHost[0].split(" ")[5] || audioPort) : audioPort;
    const kept = [];
    lines.forEach(function (line) {
      if (line.indexOf("m=audio ") === 0) {
        const bits = line.split(" ");
        bits[1] = preferredPort;
        kept.push(bits.join(" "));
        return;
      }
      if (onPageHost.length && line.indexOf("c=IN IP4 ") === 0) {
        kept.push("c=IN IP4 " + pageHost);
        return;
      }
      if (line.indexOf("a=candidate:") === 0) {
        if (isRtcpComponent(line)) return;
        if (onPageHost.length) {
          if (candidateIp(line) === pageHost) kept.push(line);
          return;
        }
        if ((line.split(" ")[5] || "") !== audioPort) return;
        kept.push(line);
        return;
      }
      if (line.indexOf("a=rtcp:") === 0) return;
      kept.push(line);
    });
    if (!kept.some(function (line) { return line.indexOf("a=candidate:") === 0; })) return sdp;
    return kept.join("\r\n") + "\r\n";
  }

  async function negotiate(session, base) {
    const pc = new RTCPeerConnection({
      iceServers: await localIceServers(),
      bundlePolicy: "max-bundle"
    });
    session.pc = pc;
    let audioTransceiver = null;
    const track = session.stream && session.stream.getAudioTracks()[0];
    if (track) {
      pc.addTrack(track, session.stream);
      audioTransceiver = pc.getTransceivers().find(function (item) {
        return item.sender && item.sender.track === track;
      });
      if (audioTransceiver) audioTransceiver.direction = "sendrecv";
    } else {
      // 建链时不挂麦克风，也不挂静音振荡器。sendrecv 让助手还能把语音送回来，
      // sender.track 为空时浏览器不发 RTP，识别端收不到静音。
      audioTransceiver = pc.addTransceiver("audio", { direction: "sendrecv" });
    }
    if (audioTransceiver) {
      preferOpus(audioTransceiver);
      session.audioSender = audioTransceiver.sender;
    }
    bindDataChannel(session, pc.createDataChannel("pipecat"));
    pc.oniceconnectionstatechange = function () {
      botAudio.dataset.ice = pc.iceConnectionState || "";
    };
    pc.onconnectionstatechange = function () {
      botAudio.dataset.connection = pc.connectionState || "";
    };
    pc.ontrack = function (event) {
      if (session.closed || !event.track || event.track.kind !== "audio") return;
      const stream = event.streams && event.streams[0] ? event.streams[0] : new MediaStream([event.track]);
      watchRemoteAudio(session, stream);
    };
    const pending = [];
    pc.onicecandidate = function (event) {
      if (!event.candidate) return;
      if (!session.pcId) {
        pending.push(event.candidate);
        return;
      }
      if (isHiddenLocal(event.candidate.candidate || "") || isRtcpComponent(event.candidate.candidate || "")) return;
      patchCandidates(base, session.pcId, [event.candidate], false).catch(function (err) {
        if (!session.closed) showError(describeFailure(err));
      });
    };
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitForIce(pc);
    if (session.closed) return;
    const gathered = pending.filter(function (candidate) {
      return candidate.candidate && !isHiddenLocal(candidate.candidate) && !isRtcpComponent(candidate.candidate);
    });
    const sdp = offerSdp(pc.localDescription.sdp, gathered);
    if (!hasRoutableCandidate(sdp)) {
      throw new PageError("连接失败：浏览器只提供了隐藏的本机地址，Pipecat 无法建立 WebRTC。请用这台机器的网卡地址打开本页后重试。");
    }
    const answer = await postOffer(base, {
      sdp: sdp,
      type: pc.localDescription.type
    });
    session.pcId = answer.pc_id;
    await pc.setRemoteDescription({ type: answer.type || "answer", sdp: answerForThisHost(answer.sdp) });
    await patchCandidates(
      base,
      answer.pc_id,
      pending.filter(function (candidate) {
        return candidate.candidate && !isHiddenLocal(candidate.candidate) && !isRtcpComponent(candidate.candidate);
      }),
      false
    );
    await waitUntilConnected(session);
  }

  async function connect() {
    if (active) return;
    clearError();
    playbackEl.textContent = "";
    heardSpeech = false;
    botAudio.dataset.heard = "0";
    botAudio.dataset.maxRms = "0";
    const session = { closed: false, torn: false, candidates: [], maxRms: 0 };
    active = session;
    connectButton.disabled = true;
    disconnectButton.disabled = false;
    baseInput.disabled = true;
    setStatus("正在连接");
    setHint("");
    let base = DEFAULT_BASE;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        session.audioCtx = new AudioCtx();
        await session.audioCtx.resume();
      }
      base = readBase();
      session.base = base;
      if (location.protocol === "file:") {
        throw new PageError("请通过 http 打开本页，不要直接打开文件。");
      }
      await checkHealth(base);
      if (session.closed) return;
      session.micOn = false;
      session.micStream = null;
      session.stream = null;
      setHint("麦克风保持关闭，不发送音频，正在连接");
      await negotiate(session, base);
      if (session.closed) return;
      setMicButton(false, !!session.audioSender);
      setStatus("已连接，麦克风关着");
      setHint("麦克风默认关闭，不会采集。需要说话时点「打开麦克风」，平时用打字。");
    } catch (err) {
      if (session.closed) return;
      showError(describeFailure(err));
      teardown(session);
      setStatus("连接失败");
    }
  }

  function disconnect() {
    const session = active;
    if (!session) {
      setStatus("已断开");
      return;
    }
    session.closed = true;
    teardown(session);
    setStatus("已断开");
    setHint("麦克风已关闭");
    playbackEl.textContent = heardSpeech ? "刚才听到过助手语音" : "";
    clearError();
  }

  connectButton.addEventListener("click", function () {
    connect();
  });
  if (micButton) {
    micButton.addEventListener("click", function () {
      const turningOn = micButton.getAttribute("aria-pressed") !== "true";
      setMic(turningOn);
    });
  }
  disconnectButton.addEventListener("click", disconnect);
  if (composerForm) {
    composerForm.addEventListener("submit", function (event) {
      event.preventDefault();
      sendTypedText();
    });
  }
  if (textInput) {
    textInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendTypedText();
      }
    });
  }
  window.addEventListener("unhandledrejection", function (event) {
    if (active && !active.closed) return;
    showError(describeFailure(event.reason || new Error("未处理的异常")));
  });

  if (baseInput) baseInput.value = DEFAULT_BASE;

  if (location.protocol === "file:") {
    showError("请通过 http 打开本页，不要直接打开文件。");
  } else {
    setStatus("未连接");
  }
})();
