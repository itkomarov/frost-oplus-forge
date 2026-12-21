/* ============================================================================
 * FROST CONTROL CENTER — KernelSU-Next WebUI Bridge & Live Controller
 * Uses window.ksu.exec() on POCO C40 with full interactive Demo Fallback
 * when opened in any desktop or mobile browser outside KernelSU Manager.
 * ============================================================================ */
(function () {
  "use strict";

  const MODULE_SCRIPT = "/data/adb/modules/frost_control_center/service.sh";
  const HAS_KSU_BRIDGE = typeof window.ksu !== "undefined" && typeof window.ksu.exec === "function";

  let ksuCallbackCounter = 0;
  let toastTimer = null;

  // Interactive demo state when previewed in a desktop browser
  const demoState = {
    device: "POCO C40 (frost)",
    soc: "JLQ JR510 + Mali-G52 MC1",
    kernel: "5.4.242-frost-ksu-susfs",
    profile: "daily",
    fps_mode: "off",
    zram_gb: "2.5",
    charge_mode: "normal",
    last_freed_mb: 0,
    cpu: {
      little_mhz: 1305,
      little_max_mhz: 1516,
      big_mhz: 1651,
      big_max_mhz: 2016,
      governor: "schedutil"
    },
    gpu: {
      load_pct: 16,
      freq_mhz: 650
    },
    memory: {
      ram_total_mb: 3842,
      ram_used_mb: 1890,
      ram_avail_mb: 1952,
      zram_total_mb: 2560,
      zram_used_mb: 540,
      zram_algo: "lz4"
    },
    battery: {
      capacity_mah: 6000,
      percent: 86,
      temp_c: 32.4,
      current_ma: -235,
      voltage_mv: 4135,
      status: "Discharging"
    }
  };

  function showToast(msg) {
    if (HAS_KSU_BRIDGE && typeof window.ksu.toast === "function") {
      try {
        window.ksu.toast(msg);
      } catch (_) {
        // Fallback to inline toast
      }
    }
    const el = document.getElementById("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("visible");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      el.classList.remove("visible");
    }, 2400);
  }

  function setConsole(msg, busy) {
    const logEl = document.getElementById("console-log");
    const dotEl = document.getElementById("console-dot");
    if (logEl) logEl.textContent = msg;
    if (dotEl) dotEl.classList.toggle("busy", Boolean(busy));
  }

  function execKsuCommand(subcmd, arg) {
    const cmdLine = arg
      ? "sh " + MODULE_SCRIPT + " " + subcmd + " " + arg
      : "sh " + MODULE_SCRIPT + " " + subcmd;

    if (!HAS_KSU_BRIDGE) {
      return simulateDemoCommand(subcmd, arg);
    }

    return new Promise(function (resolve, reject) {
      const cbName = "__frost_ksu_cb_" + (++ksuCallbackCounter) + "_" + Date.now();
      window[cbName] = function (errno, stdout, stderr) {
        delete window[cbName];
        if (errno !== 0 && !stdout) {
          reject(new Error(stderr || ("Command exited with code " + errno)));
          return;
        }
        try {
          const parsed = JSON.parse(stdout);
          resolve(parsed);
        } catch (err) {
          reject(new Error("Invalid JSON from service.sh: " + err.message));
        }
      };
      try {
        window.ksu.exec(cmdLine, "{}", cbName);
      } catch (err) {
        delete window[cbName];
        reject(err);
      }
    });
  }

  function simulateDemoCommand(subcmd, arg) {
    return new Promise(function (resolve) {
      setTimeout(function () {
        if (subcmd === "set-profile" && arg) {
          demoState.profile = arg;
          if (arg === "eco") {
            demoState.cpu = { little_mhz: 864, little_max_mhz: 1305, big_mhz: 1056, big_max_mhz: 1344, governor: "schedutil" };
            demoState.gpu = { load_pct: 9, freq_mhz: 400 };
            demoState.battery.current_ma = -155;
            demoState.battery.temp_c = 30.8;
          } else if (arg === "daily") {
            demoState.cpu = { little_mhz: 1305, little_max_mhz: 1516, big_mhz: 1651, big_max_mhz: 2016, governor: "schedutil" };
            demoState.gpu = { load_pct: 16, freq_mhz: 650 };
            demoState.battery.current_ma = -235;
            demoState.battery.temp_c = 32.4;
          } else if (arg === "fly") {
            demoState.cpu = { little_mhz: 1516, little_max_mhz: 1516, big_mhz: 1843, big_max_mhz: 2016, governor: "schedutil" };
            demoState.gpu = { load_pct: 28, freq_mhz: 750 };
            demoState.battery.current_ma = -340;
            demoState.battery.temp_c = 34.2;
          } else if (arg === "hyper") {
            demoState.cpu = { little_mhz: 1516, little_max_mhz: 1516, big_mhz: 2016, big_max_mhz: 2016, governor: "performance" };
            demoState.gpu = { load_pct: 64, freq_mhz: 800 };
            demoState.battery.current_ma = -610;
            demoState.battery.temp_c = 37.6;
          }
        } else if (subcmd === "set-fps" && arg) {
          demoState.fps_mode = arg;
        } else if (subcmd === "set-zram" && arg) {
          demoState.zram_gb = arg;
          demoState.memory.zram_total_mb = Math.round(parseFloat(arg) * 1024);
          demoState.memory.zram_used_mb = Math.min(demoState.memory.zram_used_mb, demoState.memory.zram_total_mb - 256);
        } else if (subcmd === "set-charge" && arg) {
          demoState.charge_mode = arg;
          if (arg === "boost") {
            demoState.battery.status = "Charging (18W Fast)";
            demoState.battery.current_ma = 2880;
          } else if (arg === "limit80") {
            demoState.battery.status = "80% Health Cap";
            demoState.battery.current_ma = 0;
          } else {
            demoState.battery.status = "Discharging";
            demoState.battery.current_ma = -235;
          }
        } else if (subcmd === "drop-caches-fstrim") {
          const freed = 310 + Math.floor(Math.random() * 140);
          demoState.last_freed_mb = freed;
          demoState.memory.ram_used_mb = Math.max(1120, demoState.memory.ram_used_mb - freed);
          demoState.memory.ram_avail_mb = demoState.memory.ram_total_mb - demoState.memory.ram_used_mb;
        } else {
          // Subtle live telemetry jitter in demo mode
          const jitter = Math.floor(Math.random() * 5) - 2;
          demoState.gpu.load_pct = Math.max(5, Math.min(95, demoState.gpu.load_pct + jitter));
        }

        resolve(JSON.parse(JSON.stringify(demoState)));
      }, 110);
    });
  }

  function clampPct(val, max) {
    if (!max || max <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((val / max) * 100)));
  }

  function renderTelemetry(data) {
    if (!data) return;

    const badge = document.getElementById("bridge-badge");
    if (badge) {
      badge.textContent = HAS_KSU_BRIDGE ? "KSU-NEXT ROOT" : "DEMO PREVIEW";
      badge.classList.toggle("demo", !HAS_KSU_BRIDGE);
    }

    document.getElementById("kernel-version").textContent = data.kernel || "5.4.242-frost-ksu-susfs";
    document.getElementById("gov-badge").textContent = (data.cpu && data.cpu.governor) || "schedutil";

    if (data.cpu) {
      document.getElementById("cpu-big-val").textContent = data.cpu.big_mhz + " / " + data.cpu.big_max_mhz + " MHz";
      document.getElementById("cpu-lit-val").textContent = data.cpu.little_mhz + " / " + data.cpu.little_max_mhz + " MHz";
      document.getElementById("cpu-big-bar").style.width = clampPct(data.cpu.big_mhz, 2016) + "%";
      document.getElementById("cpu-lit-bar").style.width = clampPct(data.cpu.little_mhz, 1516) + "%";
    }

    if (data.gpu) {
      const gload = Math.max(0, Math.min(100, Number(data.gpu.load_pct) || 0));
      document.getElementById("gpu-load-val").textContent = gload + "%";
      document.getElementById("gpu-freq-val").textContent = (data.gpu.freq_mhz || 650) + " MHz";
      document.getElementById("gpu-load-bar").style.width = gload + "%";
    }

    if (data.memory) {
      const rt = data.memory.ram_total_mb || 3840;
      const ru = data.memory.ram_used_mb || 1800;
      const zt = data.memory.zram_total_mb || 2560;
      const zu = data.memory.zram_used_mb || 400;
      document.getElementById("ram-usage-val").textContent = ru + " / " + rt + " MB";
      document.getElementById("ram-usage-bar").style.width = clampPct(ru, rt) + "%";
      document.getElementById("zram-usage-val").textContent = zu + " / " + zt + " MB";
      document.getElementById("zram-usage-bar").style.width = clampPct(zu, zt) + "%";
      document.getElementById("zram-algo-badge").textContent = data.memory.zram_algo || "lz4";
    }

    if (data.battery) {
      const bp = Math.max(0, Math.min(100, Number(data.battery.percent) || 0));
      const tempC = Number(data.battery.temp_c) || 32.0;
      const tempEl = document.getElementById("batt-temp-val");
      document.getElementById("batt-pct-val").textContent = bp + "%";
      document.getElementById("batt-pct-bar").style.width = bp + "%";
      document.getElementById("batt-volt-val").textContent = (data.battery.voltage_mv || 4100) + " mV";
      document.getElementById("batt-status-val").textContent = data.battery.status || "Good";
      const curMa = Number(data.battery.current_ma) || 0;
      document.getElementById("batt-curr-val").textContent = (curMa > 0 ? "+" : "") + curMa + " mA";
      tempEl.textContent = tempC.toFixed(1) + "°C";
      tempEl.classList.remove("warm", "hot");
      if (tempC >= 41.0) {
        tempEl.classList.add("hot");
      } else if (tempC >= 37.0) {
        tempEl.classList.add("warm");
      }
    }

    // Sync active buttons
    document.querySelectorAll("#profile-grid .profile-card").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-profile") === data.profile);
    });
    document.querySelectorAll("#fps-selector .seg-btn").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-fps") === String(data.fps_mode));
    });
    document.querySelectorAll("#zram-selector .seg-btn").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-zram") === String(data.zram_gb));
    });
    document.querySelectorAll("#charge-selector .seg-btn").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-charge") === String(data.charge_mode));
    });
  }

  async function runAction(label, subcmd, arg, toastText) {
    setConsole(label + "...", true);
    try {
      const updated = await execKsuCommand(subcmd, arg);
      renderTelemetry(updated);
      const doneMsg = toastText || (label + " applied.");
      setConsole(doneMsg, false);
      showToast(doneMsg);
      return updated;
    } catch (err) {
      const errMsg = "Error: " + err.message;
      setConsole(errMsg, false);
      showToast(errMsg);
      return null;
    }
  }

  function wireControls() {
    document.querySelectorAll("#profile-grid .profile-card").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const prof = btn.getAttribute("data-profile");
        const labels = {
          eco: "Eco Battery (6000 mAh)",
          daily: "Daily Smooth",
          fly: "FLY MODE",
          hyper: "HYPER GAMING"
        };
        runAction("Switching profile", "set-profile", prof, "Profile -> " + (labels[prof] || prof));
      });
    });

    document.querySelectorAll("#fps-selector .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const fps = btn.getAttribute("data-fps");
        const desc = fps === "off" ? "Stock POCO C40 props restored" : ("Game " + fps + " FPS Unlocker active");
        runAction("Updating FPS Unlocker", "set-fps", fps, desc);
      });
    });

    document.querySelectorAll("#zram-selector .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const zgb = btn.getAttribute("data-zram");
        runAction("Resizing ZRAM to " + zgb + " GB lz4", "set-zram", zgb, "ZRAM resized -> " + zgb + " GB (lz4)");
      });
    });

    document.querySelectorAll("#charge-selector .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const mode = btn.getAttribute("data-charge");
        const msgs = {
          normal: "sgm4154x Safe 2.0A limit active",
          boost: "sgm4154x 3.0A Boost enabled (<41.5°C)",
          limit80: "80% Battery Health Charge Guard active"
        };
        runAction("Setting charger limit", "set-charge", mode, msgs[mode] || mode);
      });
    });

    const purgeBtn = document.getElementById("btn-purge");
    if (purgeBtn) {
      purgeBtn.addEventListener("click", async function () {
        purgeBtn.disabled = true;
        const res = await runAction("Dropping caches & running FSTRIM", "drop-caches-fstrim", "", "");
        if (res) {
          const freed = res.last_freed_mb || 0;
          const msg = "Purged caches & trimmed /data (+" + freed + " MB available)";
          setConsole(msg, false);
          showToast(msg);
        }
        purgeBtn.disabled = false;
      });
    }

    const refreshBtn = document.getElementById("btn-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        runAction("Refreshing telemetry", "status-json", "", "Hardware telemetry synced");
      });
    }
  }

  async function refreshSilent() {
    try {
      const data = await execKsuCommand("status-json", "");
      renderTelemetry(data);
    } catch (_) {
      // Ignore transient poll errors
    }
  }

  document.addEventListener("DOMContentLoaded", async function () {
    wireControls();
    await refreshSilent();
    setConsole(
      HAS_KSU_BRIDGE
        ? "Connected to KernelSU-Next root daemon on POCO C40."
        : "Demo preview active (open inside KernelSU-Next Manager on POCO C40 for live root control).",
      false
    );
    setInterval(refreshSilent, 2500);
  });
})();
