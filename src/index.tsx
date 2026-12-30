import {
  ButtonItem,
  DropdownItem,
  PanelSection,
  PanelSectionRow,
  TextField,
  ToggleField,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { useCallback, useEffect, useRef, useState } from "react";
import { FaNetworkWired, FaPlus, FaSyncAlt, FaTrash } from "react-icons/fa";

type Protocol = "tcp" | "udp";

interface Rule {
  id: string;
  name: string;
  enabled: boolean;
  protocol: Protocol;
  bind_address: string;
  bind_port: number;
  connect_address: string;
  connect_port: number;
  timeout: number;
}

interface RuleInput {
  id?: string;
  name: string;
  enabled: boolean;
  protocol: Protocol;
  bind_address: string;
  bind_port: number;
  connect_address: string;
  connect_port: number;
  timeout: number;
}

interface PluginState {
  instance_id: string;
  seq: number;
  service_enabled: boolean;
  running: boolean;
  desired_running: boolean;
  enabled_count: number;
  rules: Rule[];
  last_error: string;
  settings_warning: string;
  is_root: boolean;
  binary_available: boolean;
  binary_path: string;
  binary_source: string;
  rinetd_version: string;
  pid: number | null;
  started_at: string | null;
}

interface ApiResult {
  ok: boolean;
  error: string;
  state: PluginState;
}

interface RuleForm {
  id: string | null;
  name: string;
  protocol: Protocol;
  bind_address: string;
  bind_port: string;
  connect_address: string;
  connect_port: string;
  timeout: string;
  enabled: boolean;
}

const getState = callable<[], PluginState>("get_state");
const saveRule = callable<[rule: RuleInput], ApiResult>("save_rule");
const deleteRule = callable<[rule_id: string], ApiResult>("delete_rule");
const setServiceEnabled = callable<[enabled: boolean], ApiResult>("set_service_enabled");
const retryService = callable<[], ApiResult>("retry_service");

const POLL_INTERVAL_MS = 3000;
const DEFAULT_UDP_TIMEOUT = 72;
const MAX_UDP_TIMEOUT = 86400;

const colors = {
  ok: "#62c554",
  warn: "#e8a33d",
  danger: "#ff8080",
  muted: "rgba(255, 255, 255, 0.64)",
};

const styles = {
  status: {
    display: "flex",
    alignItems: "center",
    gap: "7px",
    fontSize: "12px",
    lineHeight: 1.4,
    color: colors.muted,
  },
  message: {
    fontSize: "12px",
    lineHeight: 1.45,
    color: colors.muted,
    wordBreak: "break-word" as const,
  },
  error: {
    fontSize: "12px",
    lineHeight: 1.45,
    color: colors.danger,
    wordBreak: "break-word" as const,
  },
  warning: {
    fontSize: "12px",
    lineHeight: 1.45,
    color: colors.warn,
    wordBreak: "break-word" as const,
  },
  ruleTitle: {
    display: "flex",
    alignItems: "center",
    gap: "7px",
    fontWeight: 600,
    textAlign: "left" as const,
  },
  ruleRoute: {
    marginTop: "2px",
    fontSize: "12px",
    lineHeight: 1.4,
    color: colors.muted,
    textAlign: "left" as const,
    wordBreak: "break-word" as const,
  },
  hint: {
    marginTop: "3px",
    fontSize: "11px",
    lineHeight: 1.4,
    color: colors.muted,
  },
};

function emptyForm(): RuleForm {
  return {
    id: null,
    name: "",
    protocol: "tcp",
    bind_address: "0.0.0.0",
    bind_port: "",
    connect_address: "",
    connect_port: "",
    timeout: String(DEFAULT_UDP_TIMEOUT),
    enabled: true,
  };
}

function formFromRule(rule: Rule): RuleForm {
  return {
    id: rule.id,
    name: rule.name,
    protocol: rule.protocol,
    bind_address: rule.bind_address,
    bind_port: String(rule.bind_port),
    connect_address: rule.connect_address,
    connect_port: String(rule.connect_port),
    timeout: String(rule.timeout),
    enabled: rule.enabled,
  };
}

function formatEndpoint(address: string, port: number): string {
  return address.includes(":") ? `[${address}]:${port}` : `${address}:${port}`;
}

function formatRoute(rule: Rule): string {
  return `${rule.protocol.toUpperCase()} ${formatEndpoint(rule.bind_address, rule.bind_port)} → ${formatEndpoint(rule.connect_address, rule.connect_port)}`;
}

function parsePort(value: string): number | null {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const port = Number(trimmed);
  return port >= 1 && port <= 65535 ? port : null;
}

function parseTimeout(value: string): number | null {
  const trimmed = value.trim();
  if (trimmed === "") return DEFAULT_UDP_TIMEOUT;
  if (!/^\d+$/.test(trimmed)) return null;
  const seconds = Number(trimmed);
  return seconds >= 1 && seconds <= MAX_UDP_TIMEOUT ? seconds : null;
}

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

function notifyError(error: string): void {
  try {
    toaster.toast({ title: "端口转发", body: error });
  } catch {
    // Toasts are unavailable in a few Desktop preview contexts.
  }
}

function Content() {
  const [state, setState] = useState<PluginState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [form, setForm] = useState<RuleForm | null>(null);
  const [formError, setFormError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const seqRef = useRef(0);
  const instanceRef = useRef("");
  const formKey = form ? form.id ?? "__new__" : null;
  const formAnchorRef = useRef<HTMLDivElement | null>(null);

  const acceptState = useCallback((next: PluginState) => {
    if (!next) return;
    if (next.instance_id !== instanceRef.current) {
      // A backend reload starts a new sequence and may reuse low numbers.
      instanceRef.current = next.instance_id;
      seqRef.current = next.seq;
      setState(next);
      return;
    }
    if (next.seq < seqRef.current) return;
    seqRef.current = next.seq;
    setState(next);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const fetchState = async () => {
      try {
        const next = await getState();
        if (cancelled) return;
        acceptState(next);
        setLoadError("");
      } catch (error) {
        if (!cancelled) setLoadError(errorText(error));
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void fetchState();
    const timer = window.setInterval(() => void fetchState(), POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [acceptState]);

  useEffect(() => {
    if (formKey === null) return;
    // Let the form mount before scrolling the Quick Access Menu to it.
    const timer = window.setTimeout(() => {
      formAnchorRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 30);
    return () => window.clearTimeout(timer);
  }, [formKey]);

  const updateForm = (patch: Partial<RuleForm>) => {
    setForm((current) => (current ? { ...current, ...patch } : current));
    setFormError("");
  };

  const openNewForm = () => {
    setForm(emptyForm());
    setFormError("");
    setConfirmDelete(false);
  };

  const openEditForm = (rule: Rule) => {
    setForm(formFromRule(rule));
    setFormError("");
    setConfirmDelete(false);
  };

  const closeForm = () => {
    setForm(null);
    setFormError("");
    setConfirmDelete(false);
  };

  const handleServiceToggle = async (enabled: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await setServiceEnabled(enabled);
      acceptState(result.state);
      if (!result.ok) {
        notifyError(result.error || "操作失败");
      } else if (result.state.last_error) {
        notifyError(result.state.last_error);
      }
    } catch (error) {
      notifyError(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await retryService();
      acceptState(result.state);
      if (result.state.last_error) notifyError(result.state.last_error);
    } catch (error) {
      notifyError(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const handleSave = async () => {
    if (!form || busy) return;
    setFormError("");

    const bindPort = parsePort(form.bind_port);
    const connectPort = parsePort(form.connect_port);
    const timeout = form.protocol === "udp" ? parseTimeout(form.timeout) : DEFAULT_UDP_TIMEOUT;
    const bindAddress = form.bind_address.trim();
    const connectAddress = form.connect_address.trim();

    if (!bindAddress) {
      setFormError("请填写监听地址，如需监听所有网卡可填 0.0.0.0");
      return;
    }
    if (bindPort === null) {
      setFormError("监听端口必须是 1 到 65535 之间的整数");
      return;
    }
    if (!connectAddress) {
      setFormError("请填写目标地址");
      return;
    }
    if (connectPort === null) {
      setFormError("目标端口必须是 1 到 65535 之间的整数");
      return;
    }
    if (timeout === null) {
      setFormError(`UDP 超时必须是 1 到 ${MAX_UDP_TIMEOUT} 秒之间的整数`);
      return;
    }

    const payload: RuleInput = {
      name: form.name.trim(),
      enabled: form.enabled,
      protocol: form.protocol,
      bind_address: bindAddress,
      bind_port: bindPort,
      connect_address: connectAddress,
      connect_port: connectPort,
      timeout,
    };
    if (form.id) payload.id = form.id;

    setBusy(true);
    try {
      const result = await saveRule(payload);
      acceptState(result.state);
      if (!result.ok) {
        setFormError(result.error || "保存失败");
        return;
      }
      closeForm();
      if (result.state.last_error) notifyError(result.state.last_error);
    } catch (error) {
      const message = errorText(error);
      setFormError(message);
      notifyError(message);
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    if (!form?.id || busy) return;
    setBusy(true);
    try {
      const result = await deleteRule(form.id);
      acceptState(result.state);
      if (!result.ok) {
        setFormError(result.error || "删除失败");
        notifyError(result.error || "删除失败");
        return;
      }
      closeForm();
      if (result.state.last_error) notifyError(result.state.last_error);
    } catch (error) {
      notifyError(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const enabledCount = state?.enabled_count ?? 0;
  const statusColor = state?.running
    ? colors.ok
    : state?.service_enabled && enabledCount > 0
      ? colors.warn
      : colors.muted;
  const statusText = !state
    ? "正在读取状态…"
    : state.running
      ? `运行中 · ${enabledCount} 条规则生效`
      : !state.service_enabled
        ? "已暂停 · 规则已保存"
        : enabledCount === 0
          ? "待命 · 添加并启用规则后自动启动"
          : "未运行 · 请查看错误信息并重试";

  const canRetry = !!state && state.desired_running && !state.running && state.is_root && state.binary_available;

  return (
    <>
      <PanelSection title="端口转发">
        <PanelSectionRow>
          <ToggleField
            label="总开关"
            description="打开后，已启用的规则会自动生效；重启 Deck 后也会自动恢复。"
            checked={state?.service_enabled ?? false}
            disabled={!state || busy}
            onChange={(checked) => void handleServiceToggle(checked)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={styles.status}>
            <span
              style={{
                width: "8px",
                height: "8px",
                borderRadius: "50%",
                background: statusColor,
                flex: "0 0 auto",
                boxShadow: state?.running ? "0 0 6px rgba(98, 197, 84, 0.75)" : "none",
              }}
            />
            <span>{statusText}</span>
          </div>
        </PanelSectionRow>
        {state && !state.is_root && (
          <PanelSectionRow>
            <div style={styles.warning}>
              当前后端没有 root 权限，rinetd 无法启动。请确认 plugin.json 的 flags 包含 root。
            </div>
          </PanelSectionRow>
        )}
        {state && !state.binary_available && (
          <PanelSectionRow>
            <div style={styles.warning}>
              未找到 rinetd。请重新安装插件，确认 bin/rinetd 存在且可执行。
            </div>
          </PanelSectionRow>
        )}
        {state?.settings_warning && (
          <PanelSectionRow>
            <div style={styles.warning}>{state.settings_warning}</div>
          </PanelSectionRow>
        )}
        {state?.last_error && (
          <PanelSectionRow>
            <div style={styles.error}>rinetd 错误：{state.last_error}</div>
          </PanelSectionRow>
        )}
        {canRetry && (
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy} onClick={() => void handleRetry()}>
              <span style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}>
                <FaSyncAlt /> 重试启动
              </span>
            </ButtonItem>
          </PanelSectionRow>
        )}
        {loadError && (
          <PanelSectionRow>
            <div style={styles.error}>无法读取插件状态：{loadError}</div>
          </PanelSectionRow>
        )}
        {state?.binary_available && state.rinetd_version && (
          <PanelSectionRow>
            <div style={styles.hint}>
              rinetd {state.rinetd_version} · {state.binary_source === "bundled" ? "插件内置" : state.binary_source === "system" ? "系统安装" : "自定义路径"}
              {state.pid ? ` · PID ${state.pid}` : ""}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>

      {form && (
        <div ref={formAnchorRef}>
          <PanelSection title={form.id ? "编辑规则" : "添加规则"}>
            <PanelSectionRow>
              <TextField
                label="名称（可选）"
                description="仅用于在列表中识别规则"
                placeholder="例如：Minecraft 服务器"
                value={form.name}
                disabled={busy}
                onChange={(event) => updateForm({ name: event.target.value })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <DropdownItem
                label="协议"
                rgOptions={[
                  { label: "TCP", data: "tcp" },
                  { label: "UDP", data: "udp" },
                ]}
                selectedOption={form.protocol}
                disabled={busy}
                onChange={(option) => updateForm({ protocol: option.data as Protocol })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <TextField
                label="监听地址（本机）"
                placeholder="0.0.0.0"
                value={form.bind_address}
                disabled={busy}
                onChange={(event) => updateForm({ bind_address: event.target.value })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <TextField
                label="监听端口"
                placeholder="例如：25565"
                value={form.bind_port}
                disabled={busy}
                onChange={(event) => updateForm({ bind_port: event.target.value })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <TextField
                label="目标地址"
                placeholder="例如：192.168.1.50"
                value={form.connect_address}
                disabled={busy}
                onChange={(event) => updateForm({ connect_address: event.target.value })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <TextField
                label="目标端口"
                placeholder="例如：25565"
                value={form.connect_port}
                disabled={busy}
                onChange={(event) => updateForm({ connect_port: event.target.value })}
              />
            </PanelSectionRow>
            {form.protocol === "udp" && (
              <PanelSectionRow>
                <TextField
                  label="UDP 会话超时（秒）"
                  description={`无数据后多久关闭会话，默认 ${DEFAULT_UDP_TIMEOUT} 秒`}
                  value={form.timeout}
                  disabled={busy}
                  onChange={(event) => updateForm({ timeout: event.target.value })}
                />
              </PanelSectionRow>
            )}
            <PanelSectionRow>
              <ToggleField
                label="启用此规则"
                checked={form.enabled}
                disabled={busy}
                onChange={(checked) => updateForm({ enabled: checked })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <div style={styles.hint}>
                地址仅支持 IPv4 / IPv6，不支持域名。0.0.0.0 表示监听所有 IPv4 网卡；
                :: 表示监听所有 IPv6 网卡（Linux 下通常也同时占用同端口的 IPv4）。
              </div>
            </PanelSectionRow>
            {formError && (
              <PanelSectionRow>
                <div style={styles.error}>{formError}</div>
              </PanelSectionRow>
            )}
            <PanelSectionRow>
              <ButtonItem layout="below" disabled={busy} onClick={() => void handleSave()}>
                {busy ? "正在应用…" : "保存并应用"}
              </ButtonItem>
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem layout="below" disabled={busy} onClick={closeForm}>
                取消
              </ButtonItem>
            </PanelSectionRow>
            {form.id && !confirmDelete && (
              <PanelSectionRow>
                <ButtonItem layout="below" disabled={busy} onClick={() => setConfirmDelete(true)}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: "6px", color: colors.danger }}>
                    <FaTrash /> 删除此规则
                  </span>
                </ButtonItem>
              </PanelSectionRow>
            )}
            {form.id && confirmDelete && (
              <>
                <PanelSectionRow>
                  <ButtonItem layout="below" disabled={busy} onClick={() => void handleDelete()}>
                    确认删除（不可恢复）
                  </ButtonItem>
                </PanelSectionRow>
                <PanelSectionRow>
                  <ButtonItem layout="below" disabled={busy} onClick={() => setConfirmDelete(false)}>
                    取消删除
                  </ButtonItem>
                </PanelSectionRow>
              </>
            )}
          </PanelSection>
        </div>
      )}

      <PanelSection title="转发规则">
        {!state && loading && (
          <PanelSectionRow>
            <div style={styles.message}>正在加载规则…</div>
          </PanelSectionRow>
        )}
        {!form && state && (
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy || !state} onClick={openNewForm}>
              <span style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}>
                <FaPlus /> 添加转发规则
              </span>
            </ButtonItem>
          </PanelSectionRow>
        )}
        {state && state.rules.length === 0 && (
          <PanelSectionRow>
            <div style={styles.message}>
              还没有规则。添加一条后，保持总开关打开即可开始转发。
            </div>
          </PanelSectionRow>
        )}
        {state?.rules.map((rule) => (
          <PanelSectionRow key={rule.id}>
            <ButtonItem
              layout="below"
              disabled={busy}
              onClick={() => openEditForm(rule)}
            >
              <span style={styles.ruleTitle}>
                <span
                  style={{
                    width: "8px",
                    height: "8px",
                    borderRadius: "50%",
                    background: !rule.enabled ? colors.muted : rule.enabled && state.running ? colors.ok : colors.warn,
                    flex: "0 0 auto",
                  }}
                />
                <span>{rule.name}</span>
                <span style={{ fontSize: "11px", fontWeight: 400, color: colors.muted }}>
                  {rule.enabled ? "已启用" : "已停用"}
                </span>
              </span>
              <span style={styles.ruleRoute}>{formatRoute(rule)}</span>
            </ButtonItem>
          </PanelSectionRow>
        ))}
        {state && state.rules.length > 0 && (
          <PanelSectionRow>
            <div style={styles.hint}>点击规则可编辑或删除。修改后会自动写入 rinetd 配置并热重载。</div>
          </PanelSectionRow>
        )}
      </PanelSection>
    </>
  );
}

export default definePlugin(() => {
  return {
    name: "PortForwarder",
    titleView: <span>端口转发</span>,
    content: <Content />,
    icon: <FaNetworkWired />,
    onDismount() {
      console.log("Port Forwarder frontend unmounted");
    },
  };
});
