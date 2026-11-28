(function (root) {
  "use strict";

  const P = root.PongbotProtocol;
  if (!P) throw new Error("pongbot-protocol.js must load before pongbot-ble.js");
  const ACTIVE_PLAYBACK_STATES = Object.freeze([4, 6, 7, 60]);

  class NovaBleController extends EventTarget {
    constructor() {
      super();
      this.device = null;
      this.server = null;
      this.writeChar = null;
      this.notifyChar = null;
      this.phase = "disconnected";
      this.authenticated = false;
      this.serial = "";
      this.deviceInfoHex = "";
      this.wireState = null;
      this.stateDetail = 0;
      this.lastStateAt = 0;
      this.lastResponse = null;
      this.waiters = new Map();
      this.writeLock = Promise.resolve();
      this.heartbeatTimer = null;
      this.doneCounter = 0;
      this.ballCounter = 0;
      this.lastBallEvent = null;
      this.lastBallSignature = "";
      this.lastDoneSignature = "";
      this.lastStartAt = 0;
      this.disconnectRequested = false;
      this.nativeConnected = false;
      this.nativeDeviceName = "";
      this.nativeDeviceId = "";
      this.nativeConnectWaiter = null;
      this.nativeWriteWaiters = new Map();
      this.nativeWriteCounter = 0;
      this.onCharacteristicValueChanged = this.onCharacteristicValueChanged.bind(this);
      this.onGattDisconnected = this.onGattDisconnected.bind(this);
      if (this.nativeSupported) root.__nativeBluetoothEvent = payload => this.onNativeBluetoothEvent(payload);
    }

    get connected() {
      if (this.nativeSupported) return this.nativeConnected;
      return Boolean(this.device?.gatt?.connected && this.writeChar && this.notifyChar);
    }

    get ready() {
      return this.connected && this.authenticated && this.wireState === 3;
    }

    get browserSupported() {
      return this.nativeSupported || Boolean(root.isSecureContext && root.navigator?.bluetooth);
    }

    get nativeSupported() {
      try {
        return Boolean(root.NativeApp?.isNativeHost?.() && root.NativeApp?.supportsNativeBluetooth?.());
      } catch (_) {
        return false;
      }
    }

    snapshot() {
      return {
        connected: this.connected,
        ready: this.ready,
        authenticated: this.authenticated,
        phase: this.phase,
        serial: this.serial,
        deviceName: this.nativeSupported ? this.nativeDeviceName : (this.device?.name || ""),
        deviceId: this.nativeSupported ? this.nativeDeviceId : (this.device?.id || ""),
        wireState: this.wireState,
        stateDetail: this.stateDetail,
        ballCounter: this.ballCounter,
        stateName: this.wireState == null ? "Unknown" : P.stateName(this.wireState),
        browserSupported: this.browserSupported,
        transport: this.nativeSupported ? "native-android" : "web-bluetooth",
      };
    }

    emitState() {
      this.dispatchEvent(new CustomEvent("statechange", { detail: this.snapshot() }));
    }

    setPhase(phase) {
      this.phase = phase;
      this.emitState();
    }

    log(message, direction = "info", bytes = null) {
      const detail = {
        time: new Date(),
        direction,
        message,
        hex: bytes ? P.hex(bytes) : "",
      };
      this.dispatchEvent(new CustomEvent("log", { detail }));
      this.dispatchEvent(new CustomEvent("telemetry", { detail: { ...detail, perfMs: typeof performance !== "undefined" ? performance.now() : Date.now() } }));
      if (direction === "error") console.error(`[Nova] ${message}`, detail.hex);
      else console.debug(`[Nova] ${message}`, detail.hex);
    }

    async connect({ headless = false } = {}) {
      if (!this.browserSupported) {
        throw new Error(root.isSecureContext
          ? "This browser does not expose Web Bluetooth. Use Chrome/Chromium with Web Bluetooth enabled."
          : "Web Bluetooth requires a secure context. Open this app on https:// or http://localhost.");
      }
      if (this.connected) return this.snapshot();

      this.disconnectRequested = false;
      if (this.nativeSupported) return this.connectNative(headless);
      this.setPhase("choosing-device");
      this.log("Opening Nova device chooser");
      const device = await navigator.bluetooth.requestDevice({
        filters: [{ services: [P.ADVERTISEMENT_SERVICE] }],
        optionalServices: [P.SERVICE_UUID],
      });
      this.device = device;
      device.addEventListener("gattserverdisconnected", this.onGattDisconnected);

      try {
        this.setPhase("connecting");
        this.log(`Connecting to ${device.name || "selected device"}`);
        this.server = await device.gatt.connect();
        const service = await this.server.getPrimaryService(P.SERVICE_UUID);
        this.writeChar = await service.getCharacteristic(P.WRITE_UUID);
        this.notifyChar = await service.getCharacteristic(P.NOTIFY_UUID);
        await this.notifyChar.startNotifications();
        this.notifyChar.addEventListener("characteristicvaluechanged", this.onCharacteristicValueChanged);
        this.log("Notifications enabled");

        await this.authenticate();
        await this.refreshDeviceInfo().catch(error => this.log(`Device-info query skipped: ${error.message}`, "warn"));
        await this.prepareConnectionState();
        await this.sendHeartbeat().catch(error => this.log(`Initial heartbeat failed: ${error.message}`, "warn"));
        this.startHeartbeat();
        this.emitState();
        return this.snapshot();
      } catch (error) {
        this.log(`Connection failed: ${error.message}`, "error");
        this.forceDisconnect();
        throw error;
      }
    }

    async connectNative(headless = false) {
      this.setPhase("choosing-device");
      this.log("Opening native Android Nova chooser");
      await new Promise((resolve, reject) => {
        this.nativeConnectWaiter = { resolve, reject };
        try {
          if (headless && typeof root.NativeApp.bluetoothConnectSaved === "function") root.NativeApp.bluetoothConnectSaved();
          else root.NativeApp.bluetoothConnect();
        }
        catch (error) { this.nativeConnectWaiter = null; reject(error); }
      });
      try {
        this.setPhase("authenticating");
        this.log(`Connected to ${this.nativeDeviceName || "selected device"} using native Android BLE`);
        await this.authenticate();
        await this.refreshDeviceInfo().catch(error => this.log(`Device-info query skipped: ${error.message}`, "warn"));
        await this.prepareConnectionState();
        await this.sendHeartbeat().catch(error => this.log(`Initial heartbeat failed: ${error.message}`, "warn"));
        this.startHeartbeat();
        this.emitState();
        return this.snapshot();
      } catch (error) {
        this.log(`Connection failed: ${error.message}`, "error");
        this.forceDisconnect();
        throw error;
      }
    }

    async authenticate() {
      this.setPhase("authenticating");
      const accessFrame = await this.requestCommand(P.COMMANDS.access, 0x07, 5000, "access-info");
      const access = P.parseAccessFrame(accessFrame);
      this.serial = access.serial;
      this.log("Access challenge received");
      const verification = P.deriveVerification(access);
      await this.requestCommand(verification.command, 0x08, 5000, "verification");
      this.authenticated = true;
      this.log("Authentication accepted");
      this.emitState();
    }

    async refreshDeviceInfo() {
      const frame = await this.requestCommand(P.COMMANDS.info, 0x01, 4000, "device-info");
      this.deviceInfoHex = P.hex(frame.payload);
      return frame;
    }

    async prepareConnectionState() {
      const status = await this.queryStatus();
      if (status.state === 0) {
        this.setPhase("initializing");
        this.log("Robot is uninitialized; sending INIT");
        await this.requestCommand(P.COMMANDS.init, 0x80, 5000, "initialize");
        await this.waitForFree(45000);
      } else if (status.state === 2) {
        this.setPhase("initializing");
        this.log("Robot is already initializing; waiting for Ready");
        await this.waitForFree(45000);
      } else if (status.state === 3) {
        this.setPhase("ready");
      } else {
        // Do not automatically stop a robot that was already active when we connected.
        this.setPhase("connected-busy");
        this.log(`Connected while robot is ${P.stateName(status.state)}; Play will wait for Ready or require Stop`, "warn");
      }
      this.emitState();
    }

    startHeartbeat() {
      this.stopHeartbeat();
      this.heartbeatTimer = setInterval(() => {
        if (!this.connected || !this.authenticated) return;
        this.sendHeartbeat().catch(error => this.log(`Heartbeat failed: ${error.message}`, "warn"));
      }, 10000);
    }

    stopHeartbeat() {
      if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }

    async sendHeartbeat() {
      if (!this.connected || !this.authenticated) return null;
      return this.requestCommand(P.COMMANDS.heartbeat, 0x83, 3500, "heartbeat", { quiet: true });
    }

    async queryStatus() {
      const frame = await this.requestCommand(P.COMMANDS.status, 0x02, 4000, "status", { quiet: true });
      return P.parseStatusFrame(frame);
    }

    async ensureReadyForStart() {
      if (!this.connected || !this.authenticated) throw new Error("Nova is not connected and authenticated");
      let status = await this.queryStatus();
      if (status.state === 3) {
        this.setPhase("ready");
        return status;
      }
      if (status.state === 0) {
        this.setPhase("initializing");
        this.log("Robot needs initialization before Start");
        await this.requestCommand(P.COMMANDS.init, 0x80, 5000, "initialize");
        status = await this.waitForFree(45000);
        return status;
      }
      if (status.state === 2 || status.state === 5) {
        this.setPhase(status.state === 2 ? "initializing" : "stopping");
        return this.waitForFree(status.state === 2 ? 45000 : 25000);
      }
      throw new Error(`Robot is ${P.stateName(status.state)} (wire state ${status.state}); press Stop before starting a new drill`);
    }

    async waitForFree(timeoutMs = 25000) {
      const deadline = performance.now() + timeoutMs;
      let last = null;
      while (performance.now() < deadline) {
        if (!this.connected) throw new Error("Nova disconnected while waiting for Ready");
        last = await this.queryStatus();
        if (last.state === 3) {
          this.setPhase("ready");
          return last;
        }
        if (last.state === 202) throw new Error("Nova reported an error state");
        await delay(350);
      }
      throw new Error(`Timed out waiting for Ready; last state was ${last ? P.stateName(last.state) : "unknown"}`);
    }

    async startBatch(packet, { timeoutMs = 30000, description = "batch", expectedDurationMs = 0, shouldStart = null } = {}) {
      const doneBaseline = await this.beginBatch(packet, { description, shouldStart });
      if (doneBaseline == null) return null;
      return this.waitForBatchComplete(doneBaseline, timeoutMs, expectedDurationMs);
    }

    async beginBatch(packet, { description = "batch", shouldStart = null } = {}) {
      const startIsCurrent = () => typeof shouldStart !== "function" || shouldStart();
      await this.ensureReadyForStart();
      await this.sendHeartbeat().catch(() => null);
      if (!startIsCurrent()) {
        this.log(`Canceled ${description} before Start was sent`, "warn");
        return null;
      }
      const doneBaseline = this.doneCounter;
      this.lastStartAt = performance.now();
      this.lastBallSignature = "";
      this.log(`Starting ${description}`, "tx", packet);
      await this.requestCommand(packet, 0x81, 6000, "start", { logTx: false });
      if (!startIsCurrent()) {
        this.log(`Canceled ${description} while Start acknowledgement was pending; reconciling with STOP`, "warn");
        // The last status notification can still say Ready for a short period
        // after Start was accepted. Force STOP instead of allowing the usual
        // Ready fast-path to mistake that stale state for a canceled command.
        await this.stopAndWaitFree(25000, { force: true });
        return null;
      }
      this.setPhase("running");
      return doneBaseline;
    }

    async updateActiveSequence(packet, { description = "next shot pack" } = {}) {
      if (!this.connected || !this.authenticated) throw new Error("Nova is not connected and authenticated");
      let state = this.wireState;
      if (!ACTIVE_PLAYBACK_STATES.includes(state)) state = (await this.queryStatus()).state;
      if (!ACTIVE_PLAYBACK_STATES.includes(state)) {
        throw new Error(`Nova is ${P.stateName(state)} (wire state ${state}); there is no active sequence to update`);
      }
      this.log(`Queueing ${description}`, "tx", packet);
      return this.requestCommand(packet, 0x84, 6000, "live-update", { logTx: false });
    }

    async waitForBatchComplete(doneBaseline, timeoutMs, expectedDurationMs = 0) {
      const startedAt = performance.now();
      const deadline = startedAt + timeoutMs;
      let seenActive = this.wireState === 5 || ACTIVE_PLAYBACK_STATES.includes(this.wireState);
      let last = null;

      while (performance.now() < deadline) {
        if (!this.connected) throw new Error("Nova disconnected while a batch was running");
        if (this.doneCounter > doneBaseline) seenActive = true;
        last = await this.queryStatus();
        if (last.state === 5 || ACTIVE_PLAYBACK_STATES.includes(last.state)) seenActive = true;
        if (last.state === 202) throw new Error("Nova reported an error while serving");
        if (last.state === 3 && (seenActive || this.doneCounter > doneBaseline)) {
          this.setPhase("ready");
          return last;
        }
        // A very short run can enter and leave Running between status polls.
        // Only use the fallback after the packet's expected pre-pause/run time;
        // this avoids declaring a 2-second first-ball pre-pause complete at 1.5 s.
        const fallbackAfterMs = Math.max(1800, Number(expectedDurationMs) + 1200);
        if (last.state === 3 && performance.now() - startedAt > fallbackAfterMs) {
          this.log("Batch returned Ready without an observed Running/done transition", "warn");
          this.setPhase("ready");
          return last;
        }
        await delay(260);
      }
      throw new Error(`Timed out waiting for batch completion; last state was ${last ? P.stateName(last.state) : "unknown"}`);
    }

    waitForBallEvent(afterCounter = this.ballCounter, timeoutMs = 5000) {
      if (this.ballCounter > afterCounter && this.lastBallEvent) return Promise.resolve(this.lastBallEvent);
      return new Promise((resolve, reject) => {
        const cleanup = () => {
          clearTimeout(timer);
          this.removeEventListener("ball", onBall);
          this.removeEventListener("disconnect", onDisconnect);
        };
        const onBall = event => {
          if (event.detail.counter <= afterCounter) return;
          cleanup();
          resolve(event.detail);
        };
        const onDisconnect = () => {
          cleanup();
          reject(new Error("Nova disconnected while waiting for the next ball event"));
        };
        const timer = setTimeout(() => {
          cleanup();
          reject(new Error("Timed out waiting for the next Nova ball event"));
        }, Math.max(250, timeoutMs));
        this.addEventListener("ball", onBall);
        this.addEventListener("disconnect", onDisconnect, { once: true });
      });
    }

    async stopAndWaitFree(timeoutMs = 25000, { force = false } = {}) {
      if (!this.connected || !this.authenticated) return null;
      let status;
      if (!force) {
        try {
          status = await this.queryStatus();
        } catch (error) {
          this.log(`Could not read status before Stop: ${error.message}`, "warn");
        }
        if (status?.state === 3) {
          this.setPhase("ready");
          return status;
        }
      }

      this.setPhase("stopping");
      this.log("Sending STOP");
      try {
        await this.requestCommand(P.COMMANDS.stop, 0x80, 6000, "stop");
      } catch (error) {
        this.log(`STOP acknowledgement failed: ${error.message}; still polling state`, "warn");
      }
      return this.waitForFree(timeoutMs);
    }

    async stopForIdle() {
      if (!this.connected || !this.authenticated) return null;
      let status = null;
      try {
        status = await this.queryStatus();
      } catch (error) {
        this.log(`Could not read status before idle STOP: ${error.message}`, "warn");
      }
      if (status?.state === 0 || status?.state === 3) {
        this.setPhase(status.state === 3 ? "ready" : "connected-busy");
        this.log(`Idle STOP already satisfied · Nova ${status.state === 3 ? "Ready" : "Uninitialized"} · BLE retained`);
        return status;
      }
      this.setPhase("stopping");
      this.log("Sending idle STOP");
      try {
        await this.requestCommand(P.COMMANDS.stop, 0x80, 6000, "idle stop");
      } catch (error) {
        this.log(`Idle STOP acknowledgement failed: ${error.message}; still polling state`, "warn");
      }
      const deadline = performance.now() + 25000;
      while (performance.now() < deadline) {
        await delay(350);
        status = await this.queryStatus();
        if (status.state === 0) {
          this.setPhase("connected-busy");
          this.log("Idle STOP confirmed · Nova Uninitialized · BLE retained");
          return status;
        }
        if (status.state === 3) {
          this.setPhase("ready");
          this.log("Idle STOP confirmed · Nova Ready · BLE retained");
          return status;
        }
        if (status.state === 202) throw new Error("Nova reported an error state after idle STOP");
      }
      throw new Error(`Timed out confirming idle STOP; last state was ${status ? P.stateName(status.state) : "unknown"}`);
    }

    emergencyShutdown() {
      // Browser page-exit handlers cannot reliably await BLE writes. Start a
      // best-effort STOP immediately, then disconnect GATT and clear timers.
      this.disconnectRequested = true;
      this.stopHeartbeat();
      try {
        if (this.connected && this.authenticated) {
          const payload = P.toUint8(P.COMMANDS.stop);
          if (this.nativeSupported) {
            root.NativeApp?.bluetoothWrite?.(`emergency-${Date.now()}`, P.hex(payload));
          } else if (typeof this.writeChar?.writeValueWithoutResponse === "function") {
            void this.writeChar.writeValueWithoutResponse(payload).catch(() => {});
          } else if (typeof this.writeChar?.writeValue === "function") {
            void this.writeChar.writeValue(payload).catch(() => {});
          }
          this.log("Page closing: best-effort STOP queued", "tx", payload);
        }
      } catch (_) {}
      try {
        if (this.nativeSupported) root.NativeApp?.bluetoothDisconnect?.();
        else if (this.device?.gatt?.connected) this.device.gatt.disconnect();
      } catch (_) {}
      this.forceDisconnect();
    }

    async disconnect({ stopFirst = true } = {}) {
      this.disconnectRequested = true;
      if (stopFirst && this.connected && this.authenticated && this.wireState !== 3 && this.wireState !== 0) {
        await this.stopAndWaitFree().catch(error => this.log(`Could not confirm Ready before disconnect: ${error.message}`, "warn"));
      }
      this.forceDisconnect();
    }

    forceDisconnect() {
      this.stopHeartbeat();
      this.rejectAllWaiters(new Error("Nova disconnected"));
      try {
        this.notifyChar?.removeEventListener("characteristicvaluechanged", this.onCharacteristicValueChanged);
      } catch (_) {}
      try {
        this.device?.removeEventListener("gattserverdisconnected", this.onGattDisconnected);
      } catch (_) {}
      try {
        if (this.nativeSupported && this.nativeConnected) root.NativeApp?.bluetoothDisconnect?.();
        else if (this.device?.gatt?.connected) this.device.gatt.disconnect();
      } catch (_) {}
      this.server = null;
      this.writeChar = null;
      this.notifyChar = null;
      this.nativeConnected = false;
      this.nativeDeviceName = "";
      this.nativeDeviceId = "";
      if (this.nativeConnectWaiter) this.nativeConnectWaiter.reject(new Error("Nova disconnected"));
      this.nativeConnectWaiter = null;
      for (const waiter of this.nativeWriteWaiters.values()) waiter.reject(new Error("Nova disconnected"));
      this.nativeWriteWaiters.clear();
      this.authenticated = false;
      this.wireState = null;
      this.stateDetail = 0;
      this.phase = "disconnected";
      this.emitState();
    }

    onGattDisconnected() {
      const wasExpected = this.disconnectRequested;
      this.stopHeartbeat();
      this.rejectAllWaiters(new Error("Nova disconnected"));
      this.server = null;
      this.writeChar = null;
      this.notifyChar = null;
      this.nativeConnected = false;
      this.nativeDeviceName = "";
      this.nativeDeviceId = "";
      if (this.nativeConnectWaiter) this.nativeConnectWaiter.reject(new Error("Nova disconnected"));
      this.nativeConnectWaiter = null;
      for (const waiter of this.nativeWriteWaiters.values()) waiter.reject(new Error("Nova disconnected"));
      this.nativeWriteWaiters.clear();
      this.authenticated = false;
      this.wireState = null;
      this.stateDetail = 0;
      this.phase = "disconnected";
      this.log(wasExpected ? "Disconnected" : "Unexpected Bluetooth disconnect", wasExpected ? "info" : "error");
      this.emitState();
      this.dispatchEvent(new CustomEvent("disconnect", { detail: { expected: wasExpected } }));
      this.disconnectRequested = false;
    }

    onCharacteristicValueChanged(event) {
      const value = event.target.value;
      const bytes = new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
      this.processIncomingBytes(bytes);
    }

    processIncomingBytes(bytes) {
      let frame;
      try {
        frame = P.parseResponse(bytes);
      } catch (error) {
        this.log(`Malformed RX frame: ${error.message}`, "error", bytes);
        return;
      }
      this.lastResponse = frame;
      this.log(`RX opcode 0x${frame.opcode.toString(16).padStart(2, "0")}${frame.success ? "" : ` failure ${frame.status}`}`, "rx", bytes);

      if (frame.opcode === 0x02 && frame.success && frame.payload.length) {
        const previousSignature = `${this.wireState}:${this.stateDetail}`;
        const status = P.parseStatusFrame(frame);
        this.wireState = status.state;
        this.stateDetail = status.detail;
        this.lastStateAt = performance.now();
        const signature = `${status.state}:${status.detail}`;
        if (status.state === 5 && status.detail === 1 && signature !== previousSignature) this.doneCounter += 1;
        if (status.state === 3 && this.authenticated) this.phase = "ready";
        else if (status.state === 4 || status.state === 60) this.phase = "running";
        else if (status.state === 5) this.phase = "stopping";
        else if (status.state === 6) this.phase = "paused";
        else if (status.state === 2) this.phase = "initializing";
        this.dispatchEvent(new CustomEvent("status", { detail: status }));
        this.emitState();
      }

      if (frame.opcode === 0x05 && frame.success) {
        try {
          const ball = P.parseBallEventFrame(frame);
          const signature = `${ball.eventNumber}:${ball.cycleIndex}:${ball.servedCount}:${ball.recordIndex}`;
          if (signature === this.lastBallSignature) {
            this.log(`Ignoring duplicate ball event ${signature}`, "warn");
            return;
          }
          this.lastBallSignature = signature;
          this.ballCounter += 1;
          this.lastBallEvent = { ...ball, counter: this.ballCounter, receivedAt: performance.now() };
          this.dispatchEvent(new CustomEvent("ball", { detail: this.lastBallEvent }));
        } catch (error) {
          this.log(`Malformed ball event: ${error.message}`, "error", bytes);
        }
      }

      const queue = this.waiters.get(frame.opcode);
      if (queue?.length) {
        const waiter = queue.shift();
        if (!queue.length) this.waiters.delete(frame.opcode);
        clearTimeout(waiter.timer);
        waiter.resolve(frame);
      }
    }

    onNativeBluetoothEvent(payload) {
      let detail;
      try { detail = typeof payload === "string" ? JSON.parse(payload) : payload; }
      catch (error) { this.log(`Malformed native Bluetooth event: ${error.message}`, "error"); return; }
      if (!detail?.type) return;
      if (detail.type === "scan-start") {
        this.setPhase("choosing-device");
      } else if (detail.type === "connecting") {
        this.setPhase("connecting");
      } else if (detail.type === "connected") {
        this.nativeConnected = true;
        this.nativeDeviceName = detail.name || "Pongbot Nova";
        this.nativeDeviceId = detail.id || "";
        const waiter = this.nativeConnectWaiter;
        this.nativeConnectWaiter = null;
        waiter?.resolve();
        this.emitState();
      } else if (detail.type === "notification") {
        try { this.processIncomingBytes(P.bytesFromHex(detail.hex || "")); }
        catch (error) { this.log(`Malformed native BLE notification: ${error.message}`, "error"); }
      } else if (detail.type === "write-complete" || detail.type === "write-error") {
        const waiter = this.nativeWriteWaiters.get(detail.requestId);
        if (!waiter) return;
        this.nativeWriteWaiters.delete(detail.requestId);
        if (detail.type === "write-complete") waiter.resolve();
        else waiter.reject(new Error(detail.message || "Native BLE write failed"));
      } else if (detail.type === "disconnected") {
        this.onGattDisconnected();
      } else if (detail.type === "error") {
        const error = new Error(detail.message || "Native Bluetooth error");
        if (detail.operation === "connect" && this.nativeConnectWaiter) {
          const waiter = this.nativeConnectWaiter;
          this.nativeConnectWaiter = null;
          waiter.reject(error);
        } else {
          this.log(error.message, "error");
        }
      }
    }

    async sendRaw(bytes, { label = "debug raw" } = {}) {
      if (!this.connected) throw new Error("Nova is not connected");
      const command = P.toUint8(bytes);
      this.log(`TX ${label}`, "tx", command);
      await this.enqueueWrite(command);
      return command;
    }

    requestRaw(bytes, expectedOpcode, timeoutMs = 5000, label = "debug request") {
      const opcode = Number(expectedOpcode);
      if (!Number.isInteger(opcode) || opcode < 0 || opcode > 0xff) {
        return Promise.reject(new Error("Expected response opcode must be 0..255"));
      }
      return this.requestCommand(bytes, opcode, timeoutMs, label);
    }

    requestCommand(bytes, expectedOpcode, timeoutMs = 5000, label = "command", options = {}) {
      if (!this.connected) return Promise.reject(new Error("Nova is not connected"));
      const command = P.toUint8(bytes);
      const { quiet = false, logTx = true } = options;

      return new Promise((resolve, reject) => {
        const queue = this.waiters.get(expectedOpcode) || [];
        const waiter = { resolve: null, reject, timer: null };
        waiter.timer = setTimeout(() => {
          this.removeWaiter(expectedOpcode, waiter);
          reject(new Error(`${label} timed out waiting for opcode 0x${expectedOpcode.toString(16)}`));
        }, timeoutMs);
        waiter.resolve = frame => {
          if (!frame.success) {
            reject(new Error(`${label} rejected by Nova (status ${frame.status}, opcode 0x${frame.opcode.toString(16)})`));
            return;
          }
          resolve(frame);
        };
        queue.push(waiter);
        this.waiters.set(expectedOpcode, queue);

        if (!quiet && logTx) this.log(`TX ${label}`, "tx", command);
        this.enqueueWrite(command).catch(error => {
          clearTimeout(waiter.timer);
          this.removeWaiter(expectedOpcode, waiter);
          reject(error);
        });
      });
    }

    removeWaiter(opcode, waiter) {
      const queue = this.waiters.get(opcode);
      if (!queue) return;
      const index = queue.indexOf(waiter);
      if (index >= 0) queue.splice(index, 1);
      if (!queue.length) this.waiters.delete(opcode);
    }

    rejectAllWaiters(error) {
      for (const queue of this.waiters.values()) {
        for (const waiter of queue) {
          clearTimeout(waiter.timer);
          waiter.reject(error);
        }
      }
      this.waiters.clear();
    }

    enqueueWrite(bytes) {
      this.writeLock = this.writeLock.catch(() => {}).then(async () => {
        if (this.nativeSupported) {
          if (!this.nativeConnected) throw new Error("Nova is not connected");
          const requestId = `write-${++this.nativeWriteCounter}`;
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => {
              this.nativeWriteWaiters.delete(requestId);
              reject(new Error("Native BLE write timed out"));
            }, 6000);
            this.nativeWriteWaiters.set(requestId, {
              resolve:() => { clearTimeout(timer); resolve(); },
              reject:error => { clearTimeout(timer); reject(error); },
            });
            try { root.NativeApp.bluetoothWrite(requestId, P.hex(P.toUint8(bytes))); }
            catch (error) { clearTimeout(timer); this.nativeWriteWaiters.delete(requestId); reject(error); }
          });
          return;
        }
        if (!this.writeChar) throw new Error("Nova write characteristic is unavailable");
        const payload = P.toUint8(bytes);
        const properties = this.writeChar.properties || {};
        const failures = [];

        if (properties.write !== false && typeof this.writeChar.writeValueWithResponse === "function") {
          try {
            await this.writeChar.writeValueWithResponse(payload);
            return;
          } catch (error) {
            failures.push(`with-response: ${error.message}`);
          }
        }
        if (typeof this.writeChar.writeValue === "function") {
          try {
            await this.writeChar.writeValue(payload);
            return;
          } catch (error) {
            failures.push(`writeValue: ${error.message}`);
          }
        }
        if (properties.writeWithoutResponse !== false && typeof this.writeChar.writeValueWithoutResponse === "function") {
          try {
            await this.writeChar.writeValueWithoutResponse(payload);
            return;
          } catch (error) {
            failures.push(`without-response: ${error.message}`);
          }
        }
        throw new Error(`No GATT write method succeeded${failures.length ? ` (${failures.join("; ")})` : ""}`);
      });
      return this.writeLock;
    }

  }

  function delay(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
  }

  root.NovaBleController = NovaBleController;
})(typeof globalThis !== "undefined" ? globalThis : this);
