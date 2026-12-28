/* app.js - minas-root 本地控制台交互逻辑（零第三方依赖） */
(function () {
  "use strict";

  const SUN_ICON =
    '<circle cx="8" cy="8" r="3.5" stroke="currentColor" stroke-width="1.4"/>' +
    '<path d="M8 1.5V3M8 13V14.5M1.5 8H3M13 8H14.5M3.4 3.4L4.5 4.5M11.5 11.5L12.6 12.6M12.6 3.4L11.5 4.5M4.5 11.5L3.4 12.6" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>';
  const MOON_ICON =
    '<path d="M13.2 9.8A5.5 5.5 0 0 1 6.2 2.8a5.5 5.5 0 1 0 7 7Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>';

  const TAB_KEY = "minas-active-tab";
  const TABS = ["root", "ssh", "ha"];
  const STEP_STATUS_LABELS = {
    running: "进行中",
    done: "已完成",
    warn: "有注意",
    fail: "失败",
  };
  const ACTION_NAMES = {
    status: "设备安全体检",
    dry_run: "提权前试跑检查",
    run: "一键获取 root 权限",
    shell: "打开 root 命令行窗口",
    restore: "中断后还原",
    clean: "清理 SSH 公钥并恢复 /root",
    ha_keep: "Home Assistant 保活部署",
    ha_unkeep: "Home Assistant 保活卸载",
    ha_remote: "Home Assistant 远程访问开启",
    ha_unremote: "Home Assistant 远程访问关闭",
    stage_only: "暂存验证",
  };
  const ACTION_TABS = {
    status: null,
    dry_run: "root",
    run: "root",
    shell: "root",
    clean: "ssh",
    ha_keep: "ha",
    ha_unkeep: "ha",
    ha_remote: "ha",
    ha_unremote: "ha",
    restore: null,
    stage_only: null,
  };
  const ACTION_STEPS = {
    status: 0,
    dry_run: 1,
    run: 2,
    shell: 3,
    clean: 1,
    ha_keep: 1,
    ha_unkeep: 2,
    ha_remote: 3,
    ha_unremote: 4,
    restore: 0,
    stage_only: 0,
  };

  const params = new URLSearchParams(window.location.search);
  const TOKEN = params.get("token") || "";
  if (TOKEN && window.history && window.history.replaceState) {
    // 清理地址栏中的一次性令牌，避免误截屏外泄
    window.history.replaceState({}, document.title,
      window.location.pathname + (window.location.hash || ""));
  }

  const els = {
    version: document.getElementById("app-version"),
    runBadge: document.getElementById("run-badge"),
    btnGuide: document.getElementById("btn-guide"),
    btnTheme: document.getElementById("btn-theme"),
    themeIcon: document.getElementById("theme-icon"),
    themeLabel: document.getElementById("theme-label"),
    btnShutdown: document.getElementById("btn-shutdown"),
    connBanner: document.getElementById("connection-banner"),
    connBannerText: document.getElementById("connection-banner-text"),
    btnReconnect: document.getElementById("btn-reconnect"),
    guideDialog: document.getElementById("guide-dialog"),
    btnGuideClose: document.getElementById("btn-guide-close"),
    nextStepCard: document.getElementById("next-step-card"),
    nextStepTag: document.getElementById("next-step-tag"),
    nextStepText: document.getElementById("next-step-text"),
    nextStepAction: document.getElementById("next-step-action"),
    envCheck: document.getElementById("env-check"),
    envCheckHint: document.getElementById("env-check-hint"),
    flowTabs: document.getElementById("flow-tabs"),
    tabButtons: Array.from(document.querySelectorAll("#flow-tabs .hw-seg-btn")),
    tabPanels: Array.from(document.querySelectorAll(".tab-panel")),
    stepCards: Array.from(document.querySelectorAll(".step-card")),
    sshCommand: document.getElementById("ssh-command"),
    btnCopySsh: document.getElementById("btn-copy-ssh"),
    haHint: document.getElementById("ha-hint"),
    btnOpenShell: document.getElementById("btn-open-shell"),
    actionButtons: Array.from(document.querySelectorAll(".action-btn")),
    optHost: document.getElementById("opt-host"),
    optCertDir: document.getElementById("opt-cert-dir"),
    optPool: document.getElementById("opt-pool"),
    optPlugin: document.getElementById("opt-plugin"),
    optSshKey: document.getElementById("opt-ssh-key"),
    optShellPort: document.getElementById("opt-shell-port"),
    optHaPort: document.getElementById("opt-ha-port"),
    optProbeWrite: document.getElementById("opt-probe-write"),
    reportUpdated: document.getElementById("report-updated"),
    reportVerdict: document.getElementById("report-verdict"),
    reportEmpty: document.getElementById("report-empty"),
    reportContent: document.getElementById("report-content"),
    reportIdentity: document.getElementById("report-identity"),
    reportChecks: document.getElementById("report-checks"),
    reportDiffSection: document.getElementById("report-diff-section"),
    reportDiffList: document.getElementById("report-diff-list"),
    reportCard: document.getElementById("report-card"),
    btnGlobalCheck: document.getElementById("btn-global-check"),
    progressCard: document.getElementById("step-progress-card"),
    progressState: document.getElementById("progress-state"),
    progressList: document.getElementById("step-progress-list"),
    failBanner: document.getElementById("fail-banner"),
    failBannerText: document.getElementById("fail-banner-text"),
    statusLastCheck: document.getElementById("status-last-check"),
    statusRoot: document.getElementById("status-root"),
    logCurrentTask: document.getElementById("log-current-task"),
    logDetails: document.getElementById("log-details"),
    logLineCount: document.getElementById("log-line-count"),
    logStream: document.getElementById("log-stream"),
    logPlaceholder: document.getElementById("log-placeholder"),
    chkAutoscroll: document.getElementById("chk-autoscroll"),
    btnCopyLog: document.getElementById("btn-copy-log"),
    btnClearLog: document.getElementById("btn-clear-log"),
    btnScrollBottom: document.getElementById("btn-scroll-bottom"),
    confirmDialog: document.getElementById("confirm-dialog"),
    confirmQuestion: document.getElementById("confirm-question"),
    btnConfirmOk: document.getElementById("btn-confirm-ok"),
    btnConfirmCancel: document.getElementById("btn-confirm-cancel"),
  };

  let eventSource = null;
  let lastEventId = 0;
  let isRunning = false;
  let activeConfirmId = null;
  let logLines = [];
  let lastReport = null;
  let lastFailText = "";
  let currentAction = "";
  let steps = [];
  let currentStepNo = 0;
  let shutdownRequested = false;
  let beaconSent = false;
  let reloading = false;
  let reloadTimer = 0;
  let activeTab = "root";
  let recommendedAction = "status";
  let taskActive = false;

  function syncThemeButton(theme) {
    els.themeLabel.textContent = theme === "dark" ? "DARK" : "LIGHT";
    els.themeIcon.innerHTML = theme === "dark" ? MOON_ICON : SUN_ICON;
    els.btnTheme.setAttribute("aria-pressed", String(theme === "dark"));
  }

  function apiFetch(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({ "X-Minas-Token": TOKEN }, opts.headers || {});
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    return fetch(path, opts).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          const err = new Error(data.error || data.message || ("HTTP " + resp.status));
          err.status = resp.status;
          throw err;
        }
        return data;
      });
    });
  }

  function collectOptions() {
    const shellPort = parseInt(els.optShellPort.value, 10);
    const haPort = parseInt(els.optHaPort.value, 10);
    return {
      host: (els.optHost.value || "").trim() || null,
      cert_dir: (els.optCertDir.value || "").trim() || null,
      pool: (els.optPool.value || "").trim() || "pool0",
      plugin: (els.optPlugin.value || "").trim() || null,
      ssh_key: (els.optSshKey.value || "").trim() || null,
      shell_port: Number.isFinite(shellPort) ? shellPort : 2323,
      ha_port: Number.isFinite(haPort) ? haPort : 8123,
      probe_write: Boolean(els.optProbeWrite.checked),
    };
  }

  function setRunningState(running, label) {
    isRunning = Boolean(running);
    els.runBadge.textContent = isRunning ? ("运行中：" + (label || "任务")) : "空闲";
    els.runBadge.classList.toggle("status-running", isRunning);
    els.runBadge.classList.toggle("status-idle", !isRunning);
    els.logCurrentTask.textContent = isRunning ? (label || "执行中") : "就绪";
    els.actionButtons.forEach(function (btn) {
      btn.disabled = isRunning;
    });
    if (els.nextStepAction) {
      els.nextStepAction.disabled = isRunning;
    }
    syncProgressIdle();
  }

  function showConnectionBanner(message) {
    els.connBannerText.textContent = message;
    els.connBanner.classList.remove("hidden");
  }

  function hideConnectionBanner() {
    els.connBanner.classList.add("hidden");
  }

  function renderEnvCheck(envCheck) {
    if (!els.envCheck) return;
    if (!envCheck) {
      els.envCheck.className = "env-pill hidden";
      els.envCheck.textContent = "";
      els.envCheckHint.classList.add("hidden");
      els.envCheckHint.textContent = "";
      return;
    }
    const ready = Boolean(envCheck.ready);
    const count = Number(envCheck.count) || 0;
    els.envCheck.className = "env-pill " + (ready ? "is-ready" : "is-missing");
    els.envCheck.textContent = ready
      ? "桌面端证书就绪（" + count + " 套）"
      : "未检测到小米桌面端证书，请先登录 App";
    const hint = envCheck.hint || "";
    els.envCheckHint.textContent = hint;
    els.envCheckHint.classList.toggle("hidden", !hint);
  }

  function updateLogCount() {
    if (els.logLineCount) {
      els.logLineCount.textContent = logLines.length + " 行";
    }
  }

  function disableInteractions() {
    document.body.classList.add("is-shutdown");
    Array.from(document.querySelectorAll("button, input")).forEach(function (el) {
      el.disabled = true;
    });
  }

  function sendCloseBeacon() {
    // 关闭窗口/标签页时通知本地服务收尾；主动退出与页面刷新不重复发送
    if (shutdownRequested || beaconSent || reloading || !TOKEN) return;
    if (!navigator.sendBeacon) return;
    beaconSent = true;
    try {
      navigator.sendBeacon("/api/shutdown?token=" + encodeURIComponent(TOKEN));
    } catch (_) {}
  }

  function updateSshCommand() {
    if (!els.sshCommand) return;
    const identity = lastReport && lastReport.report && lastReport.report.identity;
    const inputHost = (els.optHost.value || "").trim();
    const reportHost = identity && identity.host ? String(identity.host).trim() : "";
    const usableReportHost = reportHost && reportHost !== "?" && reportHost.indexOf("…") < 0
      ? reportHost
      : "";
    const host = inputHost || usableReportHost || "<设备IP>";
    const key = (els.optSshKey.value || "").trim() || "~/.ssh/id_ed25519_minas";
    els.sshCommand.textContent = "ssh -i " + key + " root@" + host;
  }

  function updateHaHint() {
    if (!els.haHint) return;
    const rootReady = Boolean(lastReport && analyzeReport(lastReport.report).root);
    if (rootReady) {
      els.haHint.className = "hw-banner ha-hint is-ready";
      els.haHint.textContent = "最近体检显示 2323 端口已连通，可以继续部署、更新或卸载 Home Assistant 保活，或开启 / 关闭远程访问。";
    } else {
      els.haHint.className = "hw-banner ha-hint";
      els.haHint.textContent = "需设备已开启 2323 端口（未开启请先到「root 权限与终端」提权）。";
    }
  }

  function updateStatusStrip(report) {
    if (!els.statusLastCheck || !els.statusRoot) return;
    const updated = lastReport && lastReport.updated_at ? lastReport.updated_at : "尚未体检";
    els.statusLastCheck.textContent = "最近体检：" + updated;
    if (!report) {
      els.statusRoot.textContent = "2323：未知";
      els.statusRoot.className = "status-item mono";
      return;
    }
    const rootReady = Boolean(analyzeReport(report).root);
    els.statusRoot.textContent = "2323：" + (rootReady ? "已连通" : "未开启");
    els.statusRoot.className = "status-item mono " + (rootReady ? "is-ready" : "is-off");
  }

  function copyText(text, okMessage) {
    if (!text) {
      HyperWeb.toast("当前没有可复制的内容");
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        HyperWeb.toast(okMessage || "已复制到剪贴板");
      }).catch(function () {
        HyperWeb.toast("剪贴板写入受限");
      });
    } else {
      HyperWeb.toast("当前环境不支持剪贴板 API");
    }
  }

  function ensureMaximizedWindow() {
    try {
      if (window.outerWidth < window.screen.availWidth - 40
          || window.outerHeight < window.screen.availHeight - 80) {
        window.moveTo(0, 0);
        window.resizeTo(window.screen.availWidth, window.screen.availHeight);
      }
    } catch (_) {}
  }

  /* --------------------------- 使用说明弹窗 --------------------------- */

  function openGuideDialog() {
    if (!els.guideDialog) return;
    if (!els.guideDialog.open) {
      if (typeof els.guideDialog.showModal === "function") {
        els.guideDialog.showModal();
      } else {
        els.guideDialog.setAttribute("open", "");
      }
    }
  }

  function closeGuideDialog() {
    if (!els.guideDialog || !els.guideDialog.open) return;
    if (typeof els.guideDialog.close === "function") {
      els.guideDialog.close();
    } else {
      els.guideDialog.removeAttribute("open");
    }
  }

  /* ------------------------- 三标签流程切换 ------------------------- */

  function readActiveTab() {
    try {
      const hashTab = (window.location.hash || "").replace(/^#/, "");
      if (TABS.indexOf(hashTab) >= 0) return hashTab;
      const saved = window.localStorage.getItem(TAB_KEY);
      if (TABS.indexOf(saved) >= 0) return saved;
    } catch (_) {}
    return "root";
  }

  function switchTab(tab, persist) {
    if (TABS.indexOf(tab) < 0) tab = "root";
    activeTab = tab;
    els.tabButtons.forEach(function (btn) {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    els.tabPanels.forEach(function (panel) {
      panel.classList.toggle("hidden", panel.dataset.tabPanel !== tab);
    });
    setRecommendedStep(recommendedAction);
    if (persist) {
      try {
        window.localStorage.setItem(TAB_KEY, tab);
      } catch (_) {}
      try {
        if (window.history && window.history.replaceState) {
          window.history.replaceState({}, document.title,
            window.location.pathname + "#" + tab);
        }
      } catch (_) {}
    }
  }

  /* --------------------------- 下一步推荐 --------------------------- */

  function setRecommendedStep(action) {
    recommendedAction = action || "status";
    els.stepCards.forEach(function (card) {
      card.classList.remove("is-recommended");
    });
    if (els.reportCard) els.reportCard.classList.remove("is-recommended");
    if (els.btnGlobalCheck) els.btnGlobalCheck.classList.remove("is-recommended");
    if (recommendedAction === "status") {
      if (els.reportCard) els.reportCard.classList.add("is-recommended");
      if (els.btnGlobalCheck) els.btnGlobalCheck.classList.add("is-recommended");
      return;
    }
    const stepNo = ACTION_STEPS[recommendedAction] || 0;
    const targetTab = ACTION_TABS[recommendedAction] || activeTab;
    const targetId = stepNo ? ("step-card-" + targetTab + "-" + stepNo) : "";
    els.stepCards.forEach(function (card) {
      card.classList.toggle("is-recommended", card.id === targetId);
    });
  }

  function setNextStep(tone, tag, text, primary) {
    els.nextStepCard.className = "hw-card next-step-card tone-" + tone;
    els.nextStepTag.className = "next-step-tag mono tone-" + tone;
    els.nextStepTag.textContent = tag;
    els.nextStepText.textContent = text;
    const action = (primary && primary.action) || "status";
    const label = (primary && primary.label) || "立即开始：设备安全体检";
    els.nextStepAction.textContent = label;
    els.nextStepAction.dataset.action = action;
    els.nextStepAction.disabled = isRunning;
    setRecommendedStep(action);
  }

  function analyzeReport(report) {
    const checks = (report && report.checks) || [];
    const channels = (report && report.channels) || {};
    const risks = checks.filter(function (c) { return c.level === "RISK"; });
    const warns = checks.filter(function (c) { return c.level === "WARN"; });
    const sshCheck = checks.find(function (c) { return c.id === "ssh_22"; });
    const hasKeys = Boolean(sshCheck && /授权公钥/.test(sshCheck.title || ""));
    return {
      root: Boolean(channels.root),
      risks: risks,
      warns: warns,
      hasKeys: hasKeys,
    };
  }

  function updateNextStepFromReport(report) {
    if (!report) return;
    const info = analyzeReport(report);
    if (info.root || info.hasKeys || info.risks.length > 0 || info.warns.length > 0) {
      const reasons = [];
      if (info.root) reasons.push("2323 root 通道已连通");
      if (info.hasKeys) reasons.push("存在授权公钥残留");
      if (info.risks.length) reasons.push(info.risks.length + " 项 RISK 风险");
      if (info.warns.length) reasons.push(info.warns.length + " 项 WARN 提醒");
      setNextStep("danger", "需收尾",
        "检测到 " + reasons.join("、") + "。使用完毕请到「SSH 与安全收尾」标签页点「清理 SSH 公钥并恢复 /root」，然后在小米 App 重启一次设备，关闭 2323 端口。",
        { label: "去执行：清理 SSH 公钥", action: "clean" });
      return;
    }
    setNextStep("ok", "可继续",
      "体检结论：" + (report.verdict || "未发现异常") + "，2323 未开启且未发现持久化痕迹。可以执行第 1 步「提权前试跑检查」，或直接进入第 2 步「一键获取 root 权限」（弹窗确认后执行，跑完自动还原官方文件）。",
      { label: "去执行：提权前试跑检查", action: "dry_run" });
  }

  function updateNextStepForStart(ev) {
    const action = ev.action || currentAction || "status";
    setNextStep("info", "执行中",
      "正在执行「" + (ev.label || ACTION_NAMES[action] || "任务") + "」…请等待完成，不要关闭窗口。",
      { label: "正在执行…", action: action });
  }

  function updateNextStepForFailure(text) {
    const action = currentAction || "status";
    setNextStep("danger", "需处理",
      "任务未成功：" + (text || "执行失败") + "。请查看下方进度区与日志；若提权中途异常，可用折叠区「中断后还原」恢复官方插件目录。",
      { label: "等待任务结束…", action: action });
  }

  function updateNextStepForEnd(ev) {
    const action = ev.action || currentAction;
    const label = ev.label || ACTION_NAMES[action] || action || "任务";
    if (!ev.ok) {
      const reason = lastFailText || ("任务未成功完成（退出码 " + (ev.exit_code === undefined ? "?" : ev.exit_code) + "）");
      if (action === "run") {
        setNextStep("danger", "需处理",
          "「" + label + "」未成功：" + reason + "。设备已按保障自动还原。建议先执行第 1 步「提权前试跑检查」确认预检，再重试第 2 步。",
          { label: "重试：提权前试跑检查", action: "dry_run" });
      } else if (action === "restore") {
        setNextStep("danger", "需处理",
          "「" + label + "」未成功：" + reason + "。请再执行一次「中断后还原」，或展开详细技术日志确认官方插件目录状态。",
          { label: "重试：中断后还原", action: "restore" });
      } else {
        setNextStep("danger", "需处理",
          "「" + label + "」未成功：" + reason + "。请查看上方红色错误提示与详细技术日志，按提示处理后重试。",
          { label: "重试：" + (ACTION_NAMES[action] || label), action: action || "status" });
      }
      return;
    }
    switch (action) {
      case "status":
        if (lastReport) {
          updateNextStepFromReport(lastReport.report);
        } else {
          setNextStep("ok", "体检完成",
            "体检完成。可以执行第 1 步「提权前试跑检查」，或按需进入第 2 步「一键获取 root 权限」。",
            { label: "去执行：提权前试跑检查", action: "dry_run" });
        }
        break;
      case "dry_run":
        setNextStep("ok", "预检通过",
          "只读预检通过，本次没有向设备发送写请求。接下来可以执行第 2 步「一键获取 root 权限」；若想再看一次现状，可点右上角「重新体检」。",
          { label: "去执行：一键获取 root 权限", action: "run" });
        break;
      case "run":
        setNextStep("ok", "已提权",
          "root 权限已获取，官方文件已自动还原。现在可以进入第 3 步：打开 root 命令行窗口或部署 Home Assistant 保活。用完请到「SSH 与安全收尾」标签页执行「清理 SSH 公钥并恢复 /root」并重启设备。",
          { label: "打开 root 命令行窗口", action: "shell" });
        break;
      case "restore":
        setNextStep("ok", "已还原",
          "官方插件目录已还原。若本次提权过，请到「SSH 与安全收尾」标签页执行「清理 SSH 公钥并恢复 /root」并在小米 App 重启一次设备。",
          { label: "去执行：清理 SSH 公钥", action: "clean" });
        break;
      case "clean":
        setNextStep("ok", "已清理",
          "清理完成。请在小米 App 重启一次设备以关闭 2323 端口，至此收尾完成。",
          { label: "重新体检：确认清理结果", action: "status" });
        break;
      case "ha_keep":
        setNextStep("ok", "已部署",
          "Home Assistant 保活已部署。使用完毕后请到「SSH 与安全收尾」标签页执行「清理 SSH 公钥并恢复 /root」并重启设备；不再需要保活时执行「Home Assistant 保活卸载」。",
          { label: "去执行：清理 SSH 公钥", action: "clean" });
        break;
      case "ha_unkeep":
        setNextStep("ok", "已卸载",
          "Home Assistant 保活已卸载。若接下来不再使用 root，请到「SSH 与安全收尾」标签页清理公钥并重启设备。",
          { label: "去执行：清理 SSH 公钥", action: "clean" });
        break;
      case "ha_remote":
        setNextStep("ok", "已开启",
          "Home Assistant 远程访问已开启。现在可在小米智能存储 App 的 Home Assistant 卡片里用「远程访问 Home Assistant」按钮同源打开；不再需要时请到「Home Assistant 保活与远程」标签页执行「关闭 Home Assistant 远程访问」。",
          { label: "重新体检：确认状态", action: "status" });
        break;
      case "ha_unremote":
        setNextStep("ok", "已关闭",
          "Home Assistant 远程访问已关闭，nginx 反代、HA 信任配置与卡片远程按钮已还原，HA 容器已重启。",
          { label: "重新体检：确认状态", action: "status" });
        break;
      case "stage_only":
        setNextStep("ok", "已校验",
          "暂存验证完成：官方插件目录没有改名，也没有触发执行。接下来可以按需进入第 2 步「一键获取 root 权限」。",
          { label: "去执行：一键获取 root 权限", action: "run" });
        break;
      default:
        setNextStep("ok", "已完成",
          "任务已完成。请根据当前进度继续；如不再使用 root，请到「SSH 与安全收尾」标签页清理公钥并重启设备。",
          { label: "立即开始：设备安全体检", action: "status" });
    }
  }

  /* --------------------------- 执行步骤进度 --------------------------- */

  function resetProgress() {
    steps = [];
    currentStepNo = 0;
    lastFailText = "";
    hideFailBanner();
    renderProgress();
  }

  function hideFailBanner() {
    els.failBanner.classList.add("hidden");
    els.failBannerText.textContent = "";
    syncProgressIdle();
  }

  function showFailBanner(text) {
    els.failBannerText.textContent = text || "任务执行失败";
    els.failBanner.classList.remove("hidden");
    syncProgressIdle();
  }

  function syncProgressIdle() {
    if (!els.progressCard) return;
    const failVisible = !els.failBanner.classList.contains("hidden");
    const idle = !taskActive && !isRunning && steps.length === 0 && !failVisible;
    els.progressCard.classList.toggle("is-idle", idle);
  }

  function currentStep() {
    for (let i = steps.length - 1; i >= 0; i--) {
      if (steps[i].no === currentStepNo) return steps[i];
    }
    return null;
  }

  function renderProgress() {
    Array.from(els.progressList.querySelectorAll(".progress-node")).forEach(function (node) {
      node.remove();
    });

    steps.forEach(function (step) {
      const node = document.createElement("div");
      node.className = "progress-node state-" + step.status;

      const no = document.createElement("span");
      no.className = "progress-node-no mono";
      no.textContent = String(step.no).padStart(2, "0");

      const main = document.createElement("div");
      main.className = "progress-node-main";

      const head = document.createElement("div");
      head.className = "progress-node-head";
      const title = document.createElement("span");
      title.className = "progress-node-title";
      title.textContent = step.title;
      const status = document.createElement("span");
      status.className = "progress-status state-" + step.status;
      status.textContent = STEP_STATUS_LABELS[step.status] || step.status;
      head.appendChild(title);
      head.appendChild(status);
      main.appendChild(head);

      if (step.conclusion) {
        const conclusion = document.createElement("div");
        conclusion.className = "progress-node-conclusion";
        conclusion.textContent = step.conclusion;
        main.appendChild(conclusion);
      }

      node.appendChild(no);
      node.appendChild(main);
      els.progressList.appendChild(node);
    });

    if (steps.length === 0) {
      els.progressState.textContent = els.failBanner.classList.contains("hidden")
        ? "尚未开始"
        : "存在失败步骤";
      syncProgressIdle();
      return;
    }
    const hasFail = steps.some(function (s) { return s.status === "fail"; });
    const hasRunning = steps.some(function (s) { return s.status === "running"; });
    els.progressState.textContent = hasFail
      ? "存在失败步骤"
      : hasRunning
        ? "执行中"
        : "已完成 " + steps.length + " 步";
    syncProgressIdle();
  }

  function trackEvent(ev) {
    if (ev.type === "task_start") {
      steps = [];
      currentStepNo = 0;
      lastFailText = "";
      taskActive = true;
      currentAction = ev.action || "";
      hideFailBanner();
      renderProgress();
      updateNextStepForStart(ev);
      return;
    }
    if (ev.type === "step") {
      const no = Number(ev.step_no) || (steps.length + 1);
      steps.forEach(function (step) {
        if (step.status === "running") step.status = "done";
      });
      const existing = steps.find(function (step) { return step.no === no; });
      if (existing) {
        existing.title = ev.text || existing.title;
        existing.status = "running";
        existing.conclusion = "正在执行…";
      } else {
        steps.push({
          no: no,
          title: ev.text || ("步骤 " + no),
          status: "running",
          conclusion: "正在执行…",
        });
      }
      steps.sort(function (a, b) { return a.no - b.no; });
      currentStepNo = no;
      renderProgress();
      return;
    }
    if (ev.type === "ok" || ev.type === "warn") {
      const cur = currentStep();
      if (cur) {
        cur.conclusion = ev.text || "";
        if (ev.type === "warn") {
          if (cur.status !== "fail") cur.status = "warn";
        } else if (cur.status === "running") {
          cur.status = "done";
        }
      }
      renderProgress();
      return;
    }
    if (ev.type === "fail") {
      const cur = currentStep();
      if (cur) {
        cur.status = "fail";
        cur.conclusion = ev.text || "";
      }
      lastFailText = ev.text || "任务执行失败";
      showFailBanner(lastFailText);
      updateNextStepForFailure(lastFailText);
      renderProgress();
      return;
    }
    if (ev.type === "info") {
      const cur = currentStep();
      if (cur && !cur.conclusion) {
        cur.conclusion = ev.text || "";
        renderProgress();
      }
      return;
    }
    if (ev.type === "task_end") {
      taskActive = false;
      steps.forEach(function (step) {
        if (step.status === "running") step.status = ev.ok ? "done" : "fail";
      });
      if (!ev.ok && !lastFailText) {
        lastFailText = "任务未成功完成（退出码 " + (ev.exit_code === undefined ? "?" : ev.exit_code) + "）";
        showFailBanner(lastFailText);
      }
      renderProgress();
      updateNextStepForEnd(ev);
    }
  }

  function formatTag(ev) {
    if (ev.type === "step") {
      const n = String(ev.step_no || 0).padStart(2, "0");
      return "[" + n + "]";
    }
    const map = {
      ok: "OK",
      warn: "WARN",
      fail: "FAIL",
      info: "INFO",
      detail: "    ",
      task_start: "START",
      task_end: "DONE",
      confirm_request: "ASK",
      confirm_resolved: "ACK",
    };
    return map[ev.type] || ev.type.toUpperCase();
  }

  function appendLogEvent(ev) {
    if (!ev || (ev.id && ev.id <= lastEventId)) {
      return;
    }
    if (ev.id) {
      lastEventId = ev.id;
    }
    if (ev.type === "report" && ev.payload) {
      renderReport(ev.payload);
      return;
    }
    if (ev.type === "confirm_request") {
      openConfirmDialog(ev.confirm_id, ev.question || ev.text);
    }
    if (ev.type === "confirm_resolved") {
      if (activeConfirmId === ev.confirm_id && els.confirmDialog.open) {
        activeConfirmId = null;
        els.confirmDialog.close();
      }
    }
    trackEvent(ev);
    if (ev.type === "task_start") {
      setRunningState(true, ev.label || ev.action);
    }
    if (ev.type === "task_end") {
      setRunningState(false, "");
      if (ev.ok) {
        HyperWeb.toast((ev.label || ev.action) + " 已完成");
      } else {
        HyperWeb.toast((ev.label || ev.action) + " 结束（退出码 " + ev.exit_code + "）");
      }
    }

    if (els.logPlaceholder) {
      els.logPlaceholder.classList.add("hidden");
    }

    const row = document.createElement("div");
    row.className = "log-line log-type-" + ev.type;
    if (ev.type !== "blank") {
      const ts = document.createElement("span");
      ts.className = "log-ts mono";
      ts.textContent = ev.ts || "";

      const tag = document.createElement("span");
      tag.className = "log-tag mono";
      tag.textContent = formatTag(ev);

      const msg = document.createElement("span");
      msg.className = "log-msg";
      msg.textContent = ev.text || "";

      row.appendChild(ts);
      row.appendChild(tag);
      row.appendChild(msg);
      logLines.push((ev.ts || "") + " " + tag.textContent + " " + (ev.text || ""));
      updateLogCount();
    }
    els.logStream.appendChild(row);
    if (els.chkAutoscroll.checked) {
      els.logStream.scrollTop = els.logStream.scrollHeight;
    }
  }

  function renderReport(payload) {
    const report = payload && payload.report;
    if (!report) return;
    lastReport = payload;

    els.reportEmpty.classList.add("hidden");
    els.reportContent.classList.remove("hidden");
    els.reportUpdated.textContent = payload.updated_at || "刚刚";

    const verdict = report.verdict || "已完成";
    els.reportVerdict.textContent = verdict;
    els.reportVerdict.className = "hw-spec-pill";
    const checks = report.checks || [];
    const hasRisk = checks.some(function (c) { return c.level === "RISK"; });
    const hasWarn = checks.some(function (c) { return c.level === "WARN"; });
    if (hasRisk) {
      els.reportVerdict.classList.add("verdict-risk");
    } else if (hasWarn) {
      els.reportVerdict.classList.add("verdict-warn");
    } else {
      els.reportVerdict.classList.add("verdict-ok");
    }

    const identity = report.identity || {};
    const channels = report.channels || {};
    const tiles = [
      ["设备地址", identity.host || "?"],
      ["账号 UID", identity.uid || "?"],
      ["设备 DID", String(identity.did || "?").slice(0, 8)],
      ["root 通道", channels.root ? "已连通 (2323)" : "无（只读）"],
    ];
    els.reportIdentity.innerHTML = "";
    tiles.forEach(function (pair) {
      const tile = document.createElement("div");
      tile.className = "summary-tile";
      const k = document.createElement("span");
      k.className = "summary-tile-k";
      k.textContent = pair[0];
      const v = document.createElement("span");
      v.className = "summary-tile-v mono";
      v.textContent = pair[1];
      tile.appendChild(k);
      tile.appendChild(v);
      els.reportIdentity.appendChild(tile);
    });

    els.reportChecks.innerHTML = "";
    checks.forEach(function (check) {
      const item = document.createElement("div");
      item.className = "check-row";
      const badge = document.createElement("span");
      const lvl = String(check.level || "INFO").toLowerCase();
      badge.className = "level-badge mono level-" + lvl;
      badge.textContent = check.level || "INFO";

      const main = document.createElement("div");
      main.className = "check-main";
      const title = document.createElement("div");
      title.className = "check-title";
      title.textContent = check.title || "";
      main.appendChild(title);
      if (check.detail) {
        const detail = document.createElement("div");
        detail.className = "check-detail";
        detail.textContent = check.detail;
        main.appendChild(detail);
      }
      item.appendChild(badge);
      item.appendChild(main);
      els.reportChecks.appendChild(item);
    });

    const diffLines = payload.diff || [];
    els.reportDiffList.innerHTML = "";
    if (diffLines.length > 0) {
      els.reportDiffSection.classList.remove("hidden");
      diffLines.forEach(function (line) {
        const li = document.createElement("li");
        li.textContent = line;
        els.reportDiffList.appendChild(li);
      });
    } else {
      els.reportDiffSection.classList.add("hidden");
    }

    if (!isRunning) {
      updateNextStepFromReport(report);
    }
    if (els.btnGlobalCheck) {
      els.btnGlobalCheck.textContent = "重新体检";
    }
    updateSshCommand();
    updateHaHint();
    updateStatusStrip(report);
  }

  function openConfirmDialog(confirmId, question) {
    activeConfirmId = confirmId;
    els.confirmQuestion.textContent = question || "确认执行此操作吗？";
    if (!els.confirmDialog.open) {
      els.confirmDialog.showModal();
    }
  }

  function submitConfirm(accepted) {
    const cid = activeConfirmId;
    activeConfirmId = null;
    if (els.confirmDialog.open) {
      els.confirmDialog.close();
    }
    if (!cid) return;
    apiFetch("/api/confirm", {
      method: "POST",
      body: { confirm_id: cid, accepted: Boolean(accepted) },
    }).catch(function (err) {
      HyperWeb.toast("提交确认失败：" + err.message);
    });
  }

  function connectEvents() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    const url = "/api/events?token=" + encodeURIComponent(TOKEN);
    eventSource = new EventSource(url);
    const types = [
      "step", "ok", "warn", "fail", "info", "detail", "blank",
      "report", "confirm_request", "confirm_resolved", "task_start", "task_end",
    ];
    types.forEach(function (t) {
      eventSource.addEventListener(t, function (evt) {
        hideConnectionBanner();
        try {
          appendLogEvent(JSON.parse(evt.data));
        } catch (_) {}
      });
    });
    eventSource.onopen = function () {
      hideConnectionBanner();
    };
    eventSource.onerror = function () {
      showConnectionBanner("事件流连接中断，若已点击安全退出可关闭本窗口。");
    };
  }

  function runAction(action) {
    if (!action || isRunning) return;
    apiFetch("/api/run", {
      method: "POST",
      body: { action: action, options: collectOptions() },
    }).catch(function (err) {
      HyperWeb.toast("启动失败：" + err.message);
    });
  }

  function launchShell() {
    const opts = collectOptions();
    apiFetch("/api/shell", {
      method: "POST",
      body: { host: opts.host, shell_port: opts.shell_port },
    }).then(function () {
      HyperWeb.toast("已在独立终端窗口打开 2323 连接");
      setNextStep("ok", "终端已打开",
        "已打开 root 命令行窗口。用完后请到「SSH 与安全收尾」标签页清理公钥并重启设备，关闭 2323 端口。",
        { label: "去执行：清理 SSH 公钥", action: "clean" });
    }).catch(function (err) {
      HyperWeb.toast("拉起终端失败：" + err.message);
    });
  }

  function bootstrap() {
    syncThemeButton(HyperWeb.initTheme());
    ensureMaximizedWindow();
    els.btnTheme.addEventListener("click", function () {
      syncThemeButton(HyperWeb.toggleTheme());
    });

    // 使用说明弹窗
    els.btnGuide.addEventListener("click", openGuideDialog);
    els.btnGuideClose.addEventListener("click", closeGuideDialog);
    els.guideDialog.addEventListener("click", function (evt) {
      if (evt.target !== els.guideDialog) return;
      const rect = els.guideDialog.getBoundingClientRect();
      const inside = evt.clientX >= rect.left && evt.clientX <= rect.right
        && evt.clientY >= rect.top && evt.clientY <= rect.bottom;
      if (!inside) closeGuideDialog();
    });

    // 三标签流程：分段选择器 + 记住上次选中（hash 优先，便于深链与无头核对）
    HyperWeb.bindSegmented(els.flowTabs, function (btn) {
      switchTab(btn.dataset.tab, true);
    });
    switchTab(readActiveTab(), false);
    window.addEventListener("hashchange", function () {
      const hashTab = (window.location.hash || "").replace(/^#/, "");
      if (TABS.indexOf(hashTab) >= 0 && hashTab !== activeTab) {
        switchTab(hashTab, false);
      }
    });

    // 初始下一步推荐
    setNextStep("info", "开始", "点击右上角「立即体检」或本卡片的主按钮开始。这一步只读，不会改动设备。",
      { label: "立即开始：设备安全体检", action: "status" });
    renderProgress();
    updateLogCount();
    updateSshCommand();
    updateHaHint();
    updateStatusStrip(null);

    // SSH 命令随 host / ssh_key 输入与体检结果动态更新
    els.optHost.addEventListener("input", updateSshCommand);
    els.optSshKey.addEventListener("input", updateSshCommand);
    if (els.btnCopySsh) {
      els.btnCopySsh.addEventListener("click", function () {
        copyText(els.sshCommand.textContent, "SSH 命令已复制到剪贴板");
      });
    }

    // 下一步推荐卡上的直达主按钮：小白顺着主按钮一路点下去
    els.nextStepAction.addEventListener("click", function () {
      const action = els.nextStepAction.dataset.action;
      if (!action || isRunning) return;
      const targetTab = ACTION_TABS[action];
      if (targetTab && targetTab !== activeTab) {
        switchTab(targetTab, true);
      }
      if (action === "shell") {
        launchShell();
      } else {
        runAction(action);
      }
    });

    els.actionButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const action = btn.dataset.action;
        runAction(action);
      });
    });

    els.btnOpenShell.addEventListener("click", function () {
      launchShell();
    });

    els.btnClearLog.addEventListener("click", function () {
      apiFetch("/api/clear", { method: "POST", body: {} }).then(function () {
        logLines = [];
        els.logStream.innerHTML = "";
        els.logPlaceholder.classList.remove("hidden");
        els.logStream.appendChild(els.logPlaceholder);
        updateLogCount();
        resetProgress();
      }).catch(function (err) {
        HyperWeb.toast("清空失败：" + err.message);
      });
    });

    els.btnCopyLog.addEventListener("click", function () {
      copyText(logLines.join("\n"), "日志已复制到剪贴板");
    });

    els.btnScrollBottom.addEventListener("click", function () {
      els.logStream.scrollTop = els.logStream.scrollHeight;
    });

    if (els.logDetails) {
      els.logDetails.addEventListener("toggle", function () {
        if (els.logDetails.open && els.chkAutoscroll.checked) {
          els.logStream.scrollTop = els.logStream.scrollHeight;
        }
      });
    }

    els.btnConfirmOk.addEventListener("click", function () { submitConfirm(true); });
    els.btnConfirmCancel.addEventListener("click", function () { submitConfirm(false); });
    els.confirmDialog.addEventListener("cancel", function (evt) {
      evt.preventDefault();
      submitConfirm(false);
    });

    els.btnShutdown.addEventListener("click", function () {
      if (shutdownRequested) return;
      shutdownRequested = true;
      els.btnShutdown.disabled = true;
      // 先断开 SSE，避免阻塞停服广播与进程退出
      if (eventSource) {
        eventSource.close();
        eventSource = null;
      }
      apiFetch("/api/shutdown", { method: "POST", body: {} }).then(function () {
        HyperWeb.toast("本地服务已安全关闭");
        try {
          window.close();
        } catch (_) {}
        // 关窗被浏览器拦截时的兜底提示
        window.setTimeout(function () {
          if (window.closed) return;
          showConnectionBanner("本地服务已关闭，可关闭本标签页。");
          disableInteractions();
        }, 300);
      }).catch(function (err) {
        shutdownRequested = false;
        els.btnShutdown.disabled = false;
        HyperWeb.toast(err.message);
        loadStateAndConnect();
      });
    });

    els.btnReconnect.addEventListener("click", function () {
      loadStateAndConnect();
    });

    // 关闭窗口/标签页时通知服务收尾；刷新（F5/Ctrl+R）不发送，交给空闲保护
    if (window.navigation && typeof window.navigation.addEventListener === "function") {
      window.navigation.addEventListener("navigate", function (evt) {
        if (evt.navigationType === "reload") {
          reloading = true;
        }
      });
    }
    window.addEventListener("keydown", function (evt) {
      const key = (evt.key || "").toLowerCase();
      if (key === "f5" || ((evt.ctrlKey || evt.metaKey) && key === "r")) {
        reloading = true;
        window.clearTimeout(reloadTimer);
        reloadTimer = window.setTimeout(function () { reloading = false; }, 3000);
      }
    });
    window.addEventListener("pagehide", sendCloseBeacon);
    window.addEventListener("beforeunload", sendCloseBeacon);

    loadStateAndConnect();
  }

  function loadStateAndConnect() {
    apiFetch("/api/state").then(function (state) {
      hideConnectionBanner();
      if (state.version) {
        els.version.textContent = "v" + state.version;
      }
      setRunningState(state.running, state.current_label || state.current_action);
      renderEnvCheck(state.env_check);
      if (state.last_report) {
        renderReport(state.last_report);
      } else if (state.baseline && state.baseline.report) {
        renderReport(state.baseline);
      }
      (state.events || []).forEach(appendLogEvent);
      if (state.pending_confirm) {
        openConfirmDialog(state.pending_confirm.confirm_id, state.pending_confirm.question);
      }
      updateSshCommand();
      updateHaHint();
      updateStatusStrip(lastReport && lastReport.report ? lastReport.report : null);
      connectEvents();
    }).catch(function (err) {
      showConnectionBanner("无法连接本地服务：" + err.message);
    });
  }

  bootstrap();
})();
