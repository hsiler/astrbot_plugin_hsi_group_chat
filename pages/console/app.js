(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const content = $('content');
  const bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;
  const apiBase = '/api/plugin_api/astrbot_plugin_hsi_group_chat/';
  const pages = {
    overview: ['总览与追踪', '◫', '查看插件运行总览、群聊状态、功能开关与最近决策。'],
    rhythm: ['读空气与节奏', '≋', '调整回复概率，用实际规则试算不同场景。'],
    filters: ['群聊过滤与并发', '⌘', '设置群聊范围、消息过滤、戳一戳和 Smart 合并。'],
    style: ['拟人表达', '◇', '调整情绪、措辞、智能分段和回复节奏。'],
    proactive: ['主动群聊', '✦', '配置群聊低频拟人主动冒泡、全网冲浪与手动试发（私聊主动在「私聊陪伴」页独立管理）。'],
    private: ['私聊陪伴', '♡', '管理私聊会话状态、连发与纯表情互动、深夜软作息与私聊主动陪伴。'],
    voice: ['语音模式', '♪', '配置通用 OpenAI 兼容 TTS 接入、常驻/随机时间窗口语音节奏与在线试音。'],
    aliases: ['群友别名', '☷', '编辑群友的默认称呼、群昵称、QQ昵称和按群覆盖。'],
    prompts: ['提示词工作台', '¶', '编辑提示词并查看后端实际拼装的内容。'],
  };
  const configPage = { general: 'filters', rhythm: 'rhythm', filters: 'filters', private_chat: 'private', style: 'style', segment: 'style', proactive: 'proactive', voice: 'voice', prompts: 'prompts' };
  const labels = {
    aggressive: '积极', balanced: '平衡', cautious: '谨慎', normal: '正常', ignore: '忽略', downweight: '降权', force: '强触发',
    none: '无', light: '轻度', medium: '中度', heavy: '重度', silence: '拟人静默', refusal_cooldown: '拒绝冷却',
    density_cap: '达到密度上限', candidate_cooldown: '候选冷却', replied: '已回复', replied_history_pending: '待同步历史',
    decision_no: '决定跳过', decision_unavailable: '决策不可用', merged: '已合并', paused: '已暂停', cancelled: '已取消',
    reply_error: '回复失败', duplicate_reply: '相似回复', duplicate_event: '重复事件', probability_skip: '概率跳过',
    requesting_reply: '正在回复', reply_in_progress: '回复中', reply_not_sent: '未发送', disabled: '已关闭',
    disabled_during_merge: '已停用', command: '指令', user_blocked: '用户受限', group_not_allowed: '群未获准',
    blacklist_word: '黑名单词', empty: '空消息', eligible: '通过', strong: '强触发', media: '纯图或表情',
    post_decision: '仅回复阶段注入', pre_decision: '决策阶段也注入', bot_only: '仅戳机器人', all: '全部戳一戳',
    emoji_blocked: '表情包屏蔽', poke_ignored: '戳一戳已忽略', directed_dialogue: '群友定向对话',
    superseded_during_reply: '被更新的消息替代',
    group_only: '仅群聊', list: '选择性丢弃', random: '区间正态随机', fixed: '固定间隔',
    per_char: '按字符数', smart: '智能标点节奏',
    outside_active_hours: '不在活跃时段', daily_limit_reached: '已达每日上限', min_interval_not_met: '未到最小间隔',
    unanswered_limit: '连续无人回应已达上限', not_idle_enough: '聊天仍活跃', too_stale: '冷场时间过长',
    private_disabled: '私聊未启用或未选中', group_not_targeted: '群不在目标范围',
    sent: '已发送', preview: '预览', failed: '失败', ok: '就绪', busy: '处理中',
    skipped: '自主跳过', model_skip: '模型自主跳过（无合适话题）',
    thought_silent: '心念层决定保持安静', not_scheduled_yet: '未预约',
    direct: '档位 A（直接单锚点）', thought: '档位 B（心念层+表达层）',
    quiet_hours: '深夜作息时段', emoji_ignored: '忽略纯表情', emoji_reacted: '轻表态回应',
    casual_ping: '随口搭话', follow_up: '未完续聊', memory_checkin: '记忆轻触发', daily_slice: '日常切片', live_share: '顺手分享梗',
    poke_replied: '戳一戳回复', cooldown: '冷却中', react: '轻表态（不耗模型）',
    off: '暂停自动触发', always: '常驻语音', random_window: '随机时间窗口', per_reply_prob: '单条概率',
    private_only: '仅私聊', per_session: '按会话独立窗口', global: '全局共享窗口',
    active: '语音窗口中', idle: '待触发', blocked: '受护栏拦截', mp3: 'MP3', wav: 'WAV', opus: 'Opus',
    manual_window: '手动开启窗口', window_triggered: '随机窗口命中', in_window: '随机窗口期内',
    in_window_hit: '窗口期内命中', ready_to_trigger: '待随机触发', per_reply_hit: '单条概率命中',
    scope_excluded: '不在生效范围', platform_excluded: '平台已排除', mode_off: '自动触发已暂停',
    service_offline: 'TTS 服务离线', model_trigger: '模型主动触发([VOICE])',
    reply_to_voice_hit: '语音呼应命中', reply_to_voice_triggered: '语音呼应开窗',
    fallback: '已降级文字', reply: '对话回复', proactive: '主动消息',
  };
  const probabilityKeys = {
    base: '基础概率', after_reply: '回复后提升', after_turns_left: '剩余提升轮数', quality: '消息质量',
    content: '实质内容加分', idle: '久未发言回暖',
    interest: '兴趣词加成', interest_hits: '命中兴趣词', multiplier: '过滤倍率', density_count: '窗口内回复',
    density_factor: '密度倍率', fatigue_level: '疲劳等级', fatigue_streak: '连续回复轮数', fatigue_penalty: '疲劳扣减',
    frequency_factor: '频率倍率', observed_rate: '近期回复比', silence_seconds: '静默剩余', silence_messages: '静默剩余条数',
    blocked: '拦截原因', strong: '强触发', poke_boost: '戳机器人概率加成', probability: '最终概率',
  };
  const state = {
    page: 'overview', config: null, draft: null, schema: null, status: null, traces: null, aliases: null,
    rhythmTab: 'core', styleTab: 'segment', promptTab: 'decision_prompt',
    proactive: null, proactiveSession: '', proactiveResult: null, proactiveBusy: false, proactiveTab: 'preview',
    privateStatus: null, privateTab: 'sessions', privateSession: '', privateResult: null, privateBusy: false, privateActionBusy: new Set(),
    voiceStatus: null, voiceTab: 'control', voiceBusy: false, voiceTestBusy: false, voiceToggleBusy: false,
    voiceTestText: '喂，刚忙完呢，你现在在干嘛呀',
    voiceTestResult: null, voiceReplay: null, voiceReplayBusy: '', voiceTargetSession: 'global', voiceManualMinutes: 15,
    openVoiceProb: new Set(),
    connection: 'pending', errors: {}, configBusy: false, aliasBusy: false, groupBusy: new Set(), openGroups: new Set(),
    openDrawers: new Set(), aliasQuery: '',
    sim: { text: '你们周末有空', question: true, interest: false, strong: false,
      after_turns_left: 0, last_reply_minutes: 0, density_count: 0, fatigue_streak: 0, multiplier: 1 },
    sample: { history: '08:50 Alice(Alice_01) 说：梦到回去上课了\n08:51 你 说：梦到考数学了吗',
      latest: '08:53 Bob(Bob_02) 说：你们中午吃什么', emotion: '平静', note: '', closing: false, time_cue: '', quiet_cue: '' },
  };
  const percent = value => typeof value === 'number' ? `${new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(value * 100)}%` : '—';
  const number = value => typeof value === 'number' ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value) : '—';
  const time = seconds => seconds ? new Date(seconds * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
  const dateTime = seconds => seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
  const label = value => labels[value] || value || '—';
  const optionLabels = {
    poke_mode: { all: '全部戳一戳', bot_only: '仅戳机器人', ignore: '忽略' },
    scope: { all: '群聊与私聊', group_only: '仅群聊', private_only: '仅私聊' },
    keep_symbol: { all: '全部保留', none: '全部不保留', list: '选择性丢弃' },
    emoji_policy: { ignore: '忽略纯表情包', react: '轻表态（不耗模型）', normal: '正常交给模型回复' },
    proactive_mode: { direct: '档位 A · 直接单锚点（轻量省 Token）', thought: '档位 B · 心念层筛选 + 表达层（更克制）' },
    mode: { off: '暂停自动触发（可手动开窗）', always: '常驻语音（满足护栏即发）',
      random_window: '随机时间窗口（拟人化推荐）', per_reply_prob: '单条独立概率' },
    window_scope: { per_session: '按会话独立窗口', global: '全局共享窗口' },
    response_format: { mp3: 'MP3（推荐，44.1kHz 192k）', wav: 'WAV（无损）', opus: 'Opus' },
  };
  const labelFor = (fieldKey, value) => optionLabels[fieldKey]?.[value] || label(value);
  const lines = value => value.split(/\r?\n/).map(text => text.trim()).filter(Boolean);

  function element(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null) continue;
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key in node) node[key] = value;
      else node.setAttribute(key, value);
    }
    for (const child of children.flat(Infinity)) {
      if (child != null && child !== false) node.append(child);
    }
    return node;
  }

  function button(text, action, appearance = '', disabled = false) {
    return element('button', { type: 'button', className: `button ${appearance}`, onclick: action, disabled }, text);
  }
  function empty(text, action) {
    return element('div', { className: 'empty' }, element('p', {}, text), action);
  }
  function card(title, body, actions, description, { collapsed = false } = {}) {
    return element('section', { className: `card${collapsed ? ' is-collapsed' : ''}` },
      element('div', { className: 'section-head' },
        element('div', { className: 'section-head-title' }, element('h2', {}, title), description && element('small', {}, description)),
        actions),
      element('div', { className: 'card-body' }, body));
  }
  function field(title, input, id, wide = false) {
    return element('div', { id, className: `field${wide ? ' wide' : ''}` },
      element('label', { className: 'field-label', htmlFor: input.id || null }, title), input);
  }
  function textInput(value, title, change, { multiline = false, placeholder = '', rows = 2 } = {}) {
    return element(multiline ? 'textarea' : 'input', { type: multiline ? undefined : 'text', rows, value, placeholder,
      'aria-label': title, oninput: event => change(event.target.value) });
  }
  function table(headers, rows, className = '') {
    return element('div', { className: 'table-scroll', tabIndex: 0, role: 'region', 'aria-label': headers.join('、') },
      element('table', { className }, element('thead', {}, element('tr', {}, headers.map(text => element('th', { scope: 'col' }, text)))),
        element('tbody', {}, rows)));
  }
  function row(...cells) { return element('tr', {}, cells.map(cell => element('td', {}, cell))); }
  function badge(text, kind = '') { return element('span', { className: `badge ${kind}` }, text); }
  function definitionList(values, className) {
    return element('dl', { className }, values.map(([key, value]) => element('div', {}, element('dt', {}, key), element('dd', {}, value))));
  }

  function unwrap(payload) {
    if (!payload || typeof payload !== 'object') throw new Error('接口返回格式无效');
    const { status, code, success, message, data } = payload;
    const ok = ['ok', 'success', 0, 200].includes(status) || [0, 200, '0', '200'].includes(code) || success === true;
    if (status === 'error' || success === false || (code != null && !ok) || (status != null && typeof status !== 'object' && !ok)) {
      throw new Error(message || '接口请求失败');
    }
    return ok && Object.hasOwn(payload, 'data') ? unwrapData(data) : payload;
  }
  function unwrapData(data) {
    return data && typeof data === 'object' && Object.hasOwn(data, 'data') ? unwrap(data) : data;
  }
  async function api(endpoint, body) {
    if (bridge) {
      await bridge.ready();
      return unwrap(body === undefined ? await bridge.apiGet(endpoint) : await bridge.apiPost(endpoint, body));
    }
    const response = await fetch(apiBase + endpoint, body === undefined ? undefined : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok) throw new Error(payload?.message || `接口不可用（HTTP ${response.status}）`);
    return unwrap(payload);
  }

  let noticeTimer;
  function notice(text, kind = 'ok') {
    const box = $('notice');
    clearTimeout(noticeTimer);
    box.textContent = text;
    box.dataset.kind = kind;
    box.hidden = false;
    if (kind === 'ok') noticeTimer = setTimeout(() => { box.hidden = true; }, 4500);
  }
  function confirmDialog(message, { title = '请确认', confirmText = '确认', danger = false } = {}) {
    return new Promise(resolve => {
      let settled = false;
      const done = answer => {
        if (settled) return;
        settled = true;
        if (dialog.open) dialog.close();
        dialog.remove();
        resolve(answer);
      };
      const dialog = element('dialog', { className: 'confirm-dialog' },
        element('h3', {}, title),
        element('p', {}, message),
        element('div', { className: 'actions' },
          button('取消', () => done(false), 'small'),
          button(confirmText, () => done(true), danger ? 'small danger' : 'small primary')));
      dialog.addEventListener('cancel', event => { event.preventDefault(); done(false); });
      dialog.addEventListener('click', event => { if (event.target === dialog) done(false); });
      document.body.append(dialog);
      dialog.showModal();
    });
  }
  function setConnection(kind) {
    state.connection = kind;
    $('connection').dataset.kind = kind;
    $('connection').replaceChildren(element('span', { className: 'status-dot' }),
      { ok: bridge ? '已连接 AstrBot' : '已连接 API', pending: '正在连接', error: '无法连接 API' }[kind]);
  }
  function patch() {
    const changes = {};
    for (const [group, values] of Object.entries(state.draft || {})) {
      for (const [key, value] of Object.entries(values)) {
        if (JSON.stringify(value) !== JSON.stringify(state.config[group][key])) (changes[group] ??= {})[key] = value;
      }
    }
    return changes;
  }
  function updateSaveStatus() {
    const count = Object.values(patch()).reduce((total, changes) => total + Object.keys(changes).length, 0);
    const busy = state.configBusy;
    $('save').disabled = busy || count === 0;
    $('save-status').dataset.dirty = String(count > 0);
    $('save-status').textContent = busy ? '正在保存…' : count ? `${count} 项未保存` : state.config ? '配置已同步' : '';
    const bar = $('save-bar');
    if (bar) {
      bar.hidden = count === 0;
      $('save-bar-text').textContent = busy ? '正在保存并热生效…' : `已修改 ${count} 项配置`;
      $('save-float').disabled = busy;
      $('discard').disabled = busy;
    }
  }
  function discardConfig() {
    if (!state.config || state.configBusy) return;
    state.draft = structuredClone(state.config);
    updateSaveStatus();
    render();
    notice('已放弃未保存的修改');
  }
  function useConfig(config) {
    state.config = config;
    state.draft = structuredClone(config);
    updateSaveStatus();
  }
  let updatePreview = null;
  function setValue(group, key, value) {
    state.draft[group][key] = value;
    updateSaveStatus();
    updatePreview?.();
  }
  async function persistConfig() {
    if (state.configBusy) return;
    const changes = patch();
    if (Object.keys(changes).length === 0) return;
    state.configBusy = true;
    content.inert = true;
    updateSaveStatus();
    try {
      const result = await api('config', changes);
      useConfig(result.config);
      render();
      notice('配置已保存并热生效');
      void refreshOverview();
      if (state.page === 'private') void refreshPrivate();
    } catch (error) {
      notice(error.message, 'error');
    } finally {
      state.configBusy = false;
      content.inert = false;
      updateSaveStatus();
    }
  }

  function breakdown(value) {
    const percentFields = new Set(['base', 'after_reply', 'quality', 'content', 'idle', 'interest', 'fatigue_penalty', 'observed_rate', 'probability']);
    return definitionList(Object.entries(probabilityKeys).flatMap(([key, title]) => {
      if (!Object.hasOwn(value, key)) return [];
      let entry = value[key];
      if (percentFields.has(key)) entry = percent(entry);
      else if (Array.isArray(entry)) entry = entry.join('、') || '—';
      else if (typeof entry === 'boolean') entry = entry ? '是' : '否';
      else if (key === 'silence_seconds') entry = `${number(entry)} 秒`;
      else if (key.endsWith('_factor') || key === 'multiplier') entry = `×${number(entry)}`;
      else if (entry == null || typeof entry === 'string') entry = label(entry);
      return [[title, entry]];
    }), 'breakdown');
  }
  async function groupAction(group, action, title) {
    if (state.groupBusy.has(group.session)) return;
    if (['clear_cache', 'reset'].includes(action) && !(await confirmDialog(
      `确认${title}群 ${group.group_id}？`,
      { title: `${title}群聊状态`, confirmText: title, danger: action === 'reset' },
    ))) return;
    state.groupBusy.add(group.session);
    render();
    try {
      const result = await api('group/action', { session: group.session, action });
      Object.assign(state.status.groups, result.groups);
      notice(`已${title}群 ${group.group_id}`);
    } catch (error) {
      notice(error.message, 'error');
    } finally {
      state.groupBusy.delete(group.session);
      if (state.page === 'overview') render();
    }
  }
  function shortId(value) {
    const text = String(value || '');
    return text.length > 16 ? `${text.slice(0, 6)}…${text.slice(-4)}` : text;
  }
  function shortTopic(text) {
    if (!text) return '—';
    const clean = String(text).replace(/\s+/g, ' ').trim();
    const head = clean.split(/[：:；;。]/)[0].trim();
    return head.length >= 4 && head.length <= 24 ? head : clean.slice(0, 28) + (clean.length > 28 ? '…' : '');
  }
  function groupCard(group) {
    const value = group.current_probability || group.probability;
    const details = element('details', { open: state.openGroups.has(group.session), ontoggle: event => {
      if (event.target.open) state.openGroups.add(group.session);
      else state.openGroups.delete(group.session);
    } }, element('summary', {}, '当前概率拆解'), value ? breakdown(value) : element('small', {}, '暂无数据'));
    if (group.probability && group.current_probability) details.append(
      element('details', {}, element('summary', {}, '最近消息判定'), breakdown(group.probability)));
    const actions = [group.paused ? ['resume', '恢复'] : ['pause', '暂停'], ['clear_cache', '清缓存'], ['reset', '重置']];
    return element('article', { className: 'card' }, element('div', { className: 'group-head' },
      element('div', {}, element('h3', { title: group.group_id }, shortId(group.group_id)), element('small', {}, group.platform || '—')),
      element('div', {}, element('span', { className: 'group-probability' }, percent(value?.probability)), ' ',
        badge(group.paused ? '已暂停' : group.in_flight ? '处理中' : '运行中', group.paused ? 'warn' : 'good'))),
    definitionList([['静默', group.silence_seconds ? `${number(group.silence_seconds)} 秒` : '无'], ['回复密度', group.density_count],
      ['疲劳', label(group.fatigue_level)], ['情绪', group.emotion], ['待同步缓存', group.cached], ['最近活动', dateTime(group.last_seen)]], 'group-detail'),
    details, element('div', { className: 'actions' }, actions.map(([action, title]) =>
      button(title, () => groupAction(group, action, title), action === 'reset' ? 'small danger' : 'small', state.groupBusy.has(group.session)))));
  }
  function overview() {
    const groups = Object.values(state.status?.groups || {}).sort((a, b) => b.last_seen - a.last_seen);
    const summary = state.status?.summary || {};
    const cfg = state.status?.config || {};
    const pausedCount = groups.filter(group => group.paused).length;
    const stats = [
      ['已发现群聊', pausedCount ? `${groups.length}（暂停 ${pausedCount}）` : groups.length],
      ['私聊对象', summary.private_sessions ?? '—'],
      ['今日主动已发', summary.group_today_total == null ? '—' : `群 ${summary.group_today_total} · 私 ${summary.private_today_total ?? 0}`],
      ['本轮群聊决策', (state.traces || []).length],
    ];
    const switches = [
      ['群聊增强', Boolean(cfg.enabled), 'filters'],
      ['智能分段', Boolean(cfg.segment_enabled), 'style'],
      ['主动群聊', Boolean(summary.proactive_enabled), 'proactive'],
      ['联网搜索', Boolean(summary.scout_enabled), 'proactive'],
      ['私聊陪伴', Boolean(cfg.private_chat_enabled), 'private'],
      ['私聊主动', Boolean(summary.private_proactive_enabled), 'private'],
      ['语音模式', Boolean(state.config?.voice?.enabled), 'voice'],
    ];
    const switchBar = card('核心功能状态', element('div', { className: 'switch-bar' }, switches.map(([title, on, page]) =>
      element('button', { type: 'button', className: 'switch-pill', 'data-on': String(on), onclick: () => showPage(page) },
        `${title} · ${on ? '已开启' : '未开启'}`))),
    button('刷新', () => void refreshOverview(), 'small'), '点击任意模块可直达对应设置页');
    const traces = (state.traces || []).slice(0, 20).map(trace => {
      const outcome = trace.outcome || trace.filter_result;
      const kind = outcome.startsWith('replied') ? 'good' : ['reply_error', 'decision_unavailable'].includes(outcome) ? 'bad' : outcome === 'merged' ? 'warn' : '';
      const probability = trace.probability?.probability;
      return row(element('span', { className: 'col-time' }, time(trace.timestamp)),
        element('span', { className: 'col-session', title: trace.group_id }, shortId(trace.group_id)),
        element('div', { className: 'trace-text' }, trace.message),
        element('div', { title: trace.reason || trace.filter_result || undefined }, badge(label(outcome), kind),
          trace.filter_result && trace.filter_result !== outcome && element('div', {}, element('small', {}, label(trace.filter_result)))),
        percent(probability), trace.total_ms == null ? '—' : `${number(trace.total_ms)} ms`,
        trace.ai_ms == null ? '—' : `${number(trace.ai_ms)} ms`);
    });
    return element('div', { className: 'stack' },
      state.status && element('div', { className: 'stats' }, stats.map(([title, value]) =>
        element('div', { className: 'card stat' }, element('small', {}, title), element('strong', {}, value)))),
      state.status && switchBar,
      groups.length ? element('div', { className: 'group-grid' }, groups.map(groupCard))
        : empty(state.errors.status || (state.status ? '收到群消息后，群聊状态会显示在这里。' : '正在读取群聊状态…')),
      card('最近群聊决策', traces.length ? table(['时间', '群', '消息', '结果', '概率', '总耗时', 'AI 耗时'], traces) :
        empty(state.errors.traces || (state.traces ? '本次运行以来暂无群聊决策记录。' : '正在读取决策记录…')),
      button('刷新', () => void refreshOverview(), 'small'), '最多显示最近 20 条（重载插件后重新累计）'));
  }

  function openAliasModal(record = {}, { isNew = false, title = isNew ? '新建别名' : '编辑别名' } = {}) {
    const draft = {
      key: record.key || '',
      user_id: record.user_id || '',
      alias: record.alias || '',
      alt_aliases: (record.alt_aliases || []).join('\n'),
      group_nicknames: (record.group_nicknames || []).join('\n'),
      qq_nicknames: (record.qq_nicknames || []).join('\n'),
      note: record.note || '',
    };
    const overrides = Object.entries(record.group_overrides || {}).map(([gid, spec]) => ({
      gid,
      alias: typeof spec === 'string' ? spec : (spec?.alias || ''),
      note: typeof spec === 'object' && spec ? (spec.note || '') : '',
      extra: typeof spec === 'object' && spec ? Object.fromEntries(Object.entries(spec).filter(([k]) => k !== 'alias' && k !== 'note')) : {},
    }));
    const overrideList = element('div', { className: 'override-list' });
    function renderOverrides() {
      if (!overrides.length) {
        overrideList.replaceChildren(element('small', { className: 'muted' }, '未配置按群覆盖（所有群均使用上方默认称呼与备注）。'));
        return;
      }
      overrideList.replaceChildren(...overrides.map((item, idx) => element('div', { className: 'override-row' },
        textInput(item.gid, '群 ID', val => { item.gid = val; }, { placeholder: '群 ID' }),
        textInput(item.alias, '覆盖称呼', val => { item.alias = val; }, { placeholder: '该群称呼' }),
        textInput(item.note, '覆盖备注（可选）', val => { item.note = val; }, { placeholder: '该群备注（可选）' }),
        button('移除', () => { overrides.splice(idx, 1); renderOverrides(); }, 'small danger'))));
    }
    renderOverrides();
    const errorBox = element('div', { className: 'notice', 'data-kind': 'error', style: 'margin:0', hidden: true });
    const aliasInput = textInput(draft.alias, '默认称呼', val => { draft.alias = val; }, { placeholder: '例如：阿明' });
    const userIdInput = textInput(draft.user_id, '用户 ID', val => { draft.user_id = val; }, { placeholder: '可留空，按昵称绑定' });
    const saveBtn = button('保存别名', async () => {
      if (!draft.alias.trim()) {
        errorBox.textContent = '请填写默认称呼。';
        errorBox.hidden = false;
        aliasInput.focus();
        return;
      }
      const groupOverrides = {};
      for (const item of overrides) {
        const gid = item.gid.trim();
        if (!gid) continue;
        const entry = { ...item.extra };
        if (item.alias.trim()) entry.alias = item.alias.trim();
        if (item.note.trim()) entry.note = item.note.trim();
        if (Object.keys(entry).length) groupOverrides[gid] = entry;
      }
      const payload = {
        user_id: draft.user_id.trim(),
        alias: draft.alias.trim(),
        note: draft.note.trim(),
        alt_aliases: lines(draft.alt_aliases),
        group_nicknames: lines(draft.group_nicknames),
        qq_nicknames: lines(draft.qq_nicknames),
        group_overrides: groupOverrides,
      };
      if (!isNew && draft.key) payload.key = draft.key;
      saveBtn.disabled = true;
      errorBox.hidden = true;
      const ok = await aliasAction('aliases/upsert', payload, isNew ? `已新建「${payload.alias}」` : `已更新「${payload.alias}」`);
      saveBtn.disabled = false;
      if (ok) close();
    }, 'primary small');
    const close = () => {
      if (dialog.open) dialog.close();
      dialog.remove();
    };
    const dialog = element('dialog', { className: 'confirm-dialog alias-dialog' },
      element('h3', {}, title),
      errorBox,
      element('div', { className: 'alias-form' },
        element('div', { className: 'alias-form-grid' },
          field('默认称呼 *', aliasInput),
          field('用户 ID', userIdInput)),
        element('div', { className: 'alias-form-grid' },
          field('群昵称（一行一个）', textInput(draft.group_nicknames, '群昵称', val => { draft.group_nicknames = val; }, { multiline: true, rows: 3, placeholder: '无群昵称可留空' })),
          field('QQ昵称（一行一个）', textInput(draft.qq_nicknames, 'QQ昵称', val => { draft.qq_nicknames = val; }, { multiline: true, rows: 3, placeholder: '一行一个' }))),
        field('备选称呼（一行一个）', textInput(draft.alt_aliases, '备选称呼', val => { draft.alt_aliases = val; }, { multiline: true, rows: 2, placeholder: '其他常见称呼或外号' })),
        field('备注', textInput(draft.note, '备注', val => { draft.note = val; }, { multiline: true, rows: 2, placeholder: '给模型参考的人物背景或称呼说明' })),
        element('div', { className: 'field' },
          element('div', { className: 'setting-row-head' },
            element('span', { className: 'field-label' }, '按群覆盖'),
            button('+ 添加按群覆盖', () => { overrides.push({ gid: '', alias: '', note: '', extra: {} }); renderOverrides(); }, 'small')),
          overrideList)),
      element('div', { className: 'actions' }, button('取消', close, 'small'), saveBtn));
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    dialog.addEventListener('click', event => { if (event.target === dialog) close(); });
    document.body.append(dialog);
    dialog.showModal();
    aliasInput.focus();
  }
  async function aliasAction(endpoint, payload, success) {
    if (state.aliasBusy) return false;
    state.aliasBusy = true;
    render();
    try {
      await api(endpoint, payload);
      try {
        state.aliases = await api('aliases');
      } catch (error) {
        state.aliases = null;
        state.errors.aliases = error.message;
      }
      notice(state.aliases ? success : `${success}。刷新列表失败：${state.errors.aliases}`, state.aliases ? 'ok' : 'error');
      return true;
    } catch (error) {
      notice(error.message, 'error');
      return false;
    } finally {
      state.aliasBusy = false;
      if (state.page === 'aliases') render();
    }
  }
  async function copyLivingMemory() {
    try {
      const { identity_aliases: value } = await api('aliases/export_livingmemory');
      if (!value) return notice('当前没有已绑定用户 ID 的别名');
      try {
        await navigator.clipboard.writeText(value);
        notice('已复制 LivingMemory 别名');
      } catch {
        if (state.page !== 'aliases') return;
        const area = element('textarea', { rows: 6, value, readOnly: true, 'aria-label': 'LivingMemory 别名文本' });
        const dialog = element('dialog', { className: 'confirm-dialog alias-dialog' },
          element('h3', {}, 'LivingMemory 别名'), element('p', {}, '可复制下方已选中的文本。'), area,
          element('div', { className: 'actions', style: 'margin-top:14px' }, button('关闭', () => dialog.close(), 'small')));
        dialog.addEventListener('close', () => dialog.remove(), { once: true });
        document.body.append(dialog);
        dialog.showModal();
        area.select();
      }
    } catch (error) {
      notice(error.message, 'error');
    }
  }
  function aliasesPage() {
    if (!state.aliases) return empty(state.errors.aliases || '正在读取群友别名…',
      state.errors.aliases && button('重试', () => void refreshAliases(), 'small'));
    const { aliases, unaliased_members: members } = state.aliases;
    const query = state.aliasQuery.trim().toLowerCase();
    const filtered = query ? aliases.filter(item => [
      item.alias, item.user_id, item.note, ...(item.alt_aliases || []), ...(item.group_nicknames || []), ...(item.qq_nicknames || []),
    ].some(text => String(text || '').toLowerCase().includes(query))) : aliases;
    const controls = element('div', { className: 'actions' },
      button('新建别名', () => openAliasModal({}, { isNew: true }), 'primary small', state.aliasBusy),
      button('复制 LivingMemory 格式', () => void copyLivingMemory(), 'small', state.aliasBusy),
      button('清空全部别名', async () => {
        if (await confirmDialog('重置会清空当前全部别名记录。继续吗？', { title: '清空全部别名', confirmText: '清空', danger: true })) {
          void aliasAction('aliases/reset_presets', {}, '已清空别名记录');
        }
      }, 'small danger', state.aliasBusy));
    const filterInput = element('input', {
      type: 'search', className: 'alias-filter', value: state.aliasQuery,
      placeholder: '筛选称呼、昵称或用户 ID…', 'aria-label': '筛选群友别名',
      oninput: event => {
        state.aliasQuery = event.target.value;
        const pos = event.target.selectionStart;
        render();
        const nextInput = content.querySelector('.alias-filter');
        if (nextInput) { nextInput.focus(); nextInput.setSelectionRange(pos, pos); }
      },
    });
    const listBody = filtered.length ? element('div', { className: 'alias-list' }, filtered.map(record => {
      const chips = [
        ...(record.alt_aliases || []).map(v => ['备选', v]),
        ...(record.group_nicknames || []).map(v => ['群昵称', v]),
        ...(record.qq_nicknames || []).map(v => ['QQ昵称', v]),
      ];
      const overrideCount = Object.keys(record.group_overrides || {}).length;
      return element('div', { className: 'alias-item' },
        element('div', { className: 'alias-main' },
          element('div', { className: 'alias-title-row' },
            element('span', { className: 'alias-name' }, record.alias || '未命名'),
            record.user_id ? element('span', { className: 'alias-id', title: record.user_id }, shortId(record.user_id))
              : badge('按昵称绑定'),
            overrideCount > 0 && badge(`按群覆盖 ${overrideCount} 个`, 'good')),
          chips.length > 0 && element('div', { className: 'alias-tags' }, chips.map(([kind, val]) =>
            element('span', { className: 'alias-chip' }, element('small', {}, kind), val))),
          record.note && element('div', { className: 'alias-note', title: record.note }, record.note)),
        element('div', { className: 'actions' },
          button('编辑', () => openAliasModal(record, { isNew: false }), 'small', state.aliasBusy),
          button('删除', async () => {
            if (await confirmDialog(`删除「${record.alias}」的别名记录？`, { title: '删除别名', confirmText: '删除', danger: true })) {
              void aliasAction('aliases/delete', { key: record.key }, `已删除「${record.alias}」`);
            }
          }, 'small danger', state.aliasBusy)));
    })) : empty(query ? `未找到匹配「${state.aliasQuery}」的别名。` : '还没有别名记录。');
    return element('div', { className: 'stack' },
      card('已配置别名', element('div', { className: 'stack' },
        aliases.length > 0 && element('div', { className: 'setting-row-head' }, filterInput,
          element('small', { className: 'muted' }, query ? `匹配 ${filtered.length} / ${aliases.length} 条` : `共 ${aliases.length} 位群友`)),
        listBody), controls, '点击「编辑」可在弹窗中修改称呼、昵称、备注与按群覆盖'),
      card('最近出现但未设别名的群友', members.length ? element('div', { className: 'member-list' }, members.map(member => {
        const title = member.group_nickname || member.qq_nickname || member.nickname || member.user_id;
        return element('div', { className: 'member' }, element('div', {}, element('strong', {}, title),
          member.group_nickname && element('div', {}, element('small', {}, `群昵称：${member.group_nickname}`)),
          member.qq_nickname && element('div', {}, element('small', {}, `QQ昵称：${member.qq_nickname}`)),
          member.nickname && member.nickname !== member.group_nickname && member.nickname !== member.qq_nickname &&
            element('div', {}, element('small', {}, `昵称：${member.nickname}`)),
          element('div', {}, element('small', {}, `${member.user_id} · ${dateTime(member.last_seen)}`))),
        button('补别名', () => openAliasModal({
          user_id: member.user_id,
          alias: title,
          group_nicknames: member.group_nickname ? [member.group_nickname] : [],
          qq_nicknames: member.qq_nickname ? [member.qq_nickname] : [],
        }, { isNew: true, title: `为「${title}」补充别名` }), 'small', state.aliasBusy));
      })) : empty('暂无待补全的群友。')));
  }

  const sliders = {
    trigger_probability: 1, proactive_trigger_probability: 1, base_probability: 1, after_reply_probability: 1, question_boost: 1, water_penalty: 1,
    content_boost: 1, idle_boost: 1, interest_boost: 1,
    density_soft_ratio: 1, fatigue_light_penalty: 1, fatigue_medium_penalty: 1, fatigue_heavy_penalty: 1,
    fatigue_closing_probability: 1, frequency_target: 1, frequency_decrease_factor: 1, frequency_increase_factor: 3,
    emoji_probability_decay: 1, poke_bot_probability_boost: 1, poke_reverse_probability: 1,
    directed_dialogue_multiplier: 1, inferred_dialogue_multiplier: 1,
    media_multiplier: 1, at_others_multiplier: 1, dedupe_threshold: 1, typo_rate: 1, typing_max_delay: 5,
  };
  const boundedSliders = new Set(['trigger_probability', 'proactive_trigger_probability', 'emoji_probability_decay', 'poke_bot_probability_boost', 'poke_reverse_probability',
    'directed_dialogue_multiplier', 'inferred_dialogue_multiplier']);
  function tagInput(value, title, change, id) {
    let tags = [...value];
    const list = element('div', { className: 'tags' });
    const input = element('input', { type: 'text', id, placeholder: '输入词条后按 Enter', 'aria-label': title });
    function update(next, focus) {
      tags = next;
      draw();
      change(tags);
      if (focus) input.focus();
    }
    function draw() {
      list.replaceChildren(...tags.map(tag => element('span', { className: 'tag' }, tag,
        element('button', { type: 'button', 'aria-label': `移除 ${tag}`, onclick: () => update(tags.filter(item => item !== tag), true) }, '×'))));
    }
    function add() {
      const value = input.value.trim();
      if (value && !tags.includes(value)) update([...tags, value], false);
      input.value = '';
      input.focus();
    }
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        add();
      }
    });
    draw();
    return element('div', { className: 'tag-control' }, list,
      element('div', { className: 'tag-input' }, input, button('添加', add, 'small')));
  }
  function numberInput(value, title, change, { integer = false, max, step, id } = {}) {
    const input = element('input', { id, type: 'number', 'aria-label': title, min: 0, max, step: step ?? (integer ? 1 : 'any'), value });
    let last = value;
    input.addEventListener('input', () => {
      const next = input.valueAsNumber;
      const valid = input.validity.valid || (!integer && input.validity.stepMismatch);
      if (valid && Number.isFinite(next) && next >= 0 && (!integer || Number.isSafeInteger(next))) {
        last = next;
        change(next);
      }
    });
    input.addEventListener('blur', () => {
      if (input.valueAsNumber !== last) input.value = last;
    });
    return input;
  }
  const percentSliders = new Set([
    'trigger_probability', 'proactive_trigger_probability', 'base_probability', 'after_reply_probability',
    'question_boost', 'water_penalty', 'content_boost', 'idle_boost', 'interest_boost', 'density_soft_ratio',
    'fatigue_light_penalty', 'fatigue_medium_penalty', 'fatigue_heavy_penalty', 'fatigue_closing_probability',
    'frequency_target', 'emoji_probability_decay', 'poke_bot_probability_boost', 'poke_reverse_probability',
    'dedupe_threshold', 'typo_rate',
  ]);
  const multiplierSliders = new Set([
    'frequency_decrease_factor', 'frequency_increase_factor',
    'directed_dialogue_multiplier', 'inferred_dialogue_multiplier', 'media_multiplier', 'at_others_multiplier',
  ]);
  function sliderUnit(key, val) {
    if (percentSliders.has(key)) return percent(val);
    if (multiplierSliders.has(key)) return `×${number(val)}`;
    if (key === 'typing_max_delay') return `${number(val)}s`;
    return '';
  }
  function slider(value, title, change, max, id, bounded, key = '') {
    const range = element('input', { type: 'range', min: 0, max: bounded ? max : Math.max(max, value), step: 0.01, value, 'aria-label': `${title}滑块` });
    const unitText = sliderUnit(key, value);
    const unitNode = unitText ? element('span', { className: 'range-unit' }, unitText) : null;
    const exact = numberInput(value, title, next => {
      range.max = bounded ? max : Math.max(max, next);
      range.value = next;
      if (unitNode) unitNode.textContent = sliderUnit(key, next);
      change(next);
    }, { id, max: bounded ? max : undefined, step: 0.05 });
    range.addEventListener('input', () => {
      exact.value = range.value;
      exact.dispatchEvent(new Event('input'));
    });
    return element('div', { className: `range${unitNode ? ' has-unit' : ''}` }, range, exact, unitNode);
  }
  function switchControl(value, title, change, id, showStateText = false) {
    const stateLabel = showStateText ? element('span', {}, value ? '已开启' : '已关闭') : null;
    const input = element('input', {
      type: 'checkbox', className: 'switch-input', id, checked: Boolean(value), 'aria-label': title,
      onchange: event => {
        const checked = event.target.checked;
        if (stateLabel) stateLabel.textContent = checked ? '已开启' : '已关闭';
        change(checked);
      },
    });
    return element('label', { className: 'switch' }, stateLabel, input);
  }
  function toggle(value, title, change, id) {
    return element('label', { className: 'toggle' }, element('input', { type: 'checkbox', id, checked: value,
      onchange: event => change(event.target.checked) }), title);
  }
  function select(value, choices, title, change, id) {
    const control = element('select', { id, 'aria-label': title, onchange: event => change(event.target.value) }, choices.map(([key, text]) =>
      element('option', { value: key }, text)));
    control.value = value;
    return control;
  }
  function setting(group, key) {
    const spec = state.schema?.[group]?.items?.[key];
    if (!spec) {
      return element('div', { className: 'setting-row' },
        element('small', { className: 'muted' }, `配置项 ${group}.${key} 需重启或重载插件后显示`));
    }
    const { description: title, type, hint } = spec;
    const value = state.draft?.[group]?.[key] !== undefined ? state.draft[group][key] : spec.default;
    const id = `config-${group}-${key}`;
    const inputId = `${id}-input`;
    const change = next => setValue(group, key, next);
    const help = hint ? element('small', { className: 'muted' }, hint) : null;
    const promptRows = group === 'proactive' && ['prompt', 'scout_prompt', 'feed_prompt'].includes(key)
      ? (key === 'prompt' ? 12 : 7)
      : group === 'private_chat' && key === 'proactive_prompt' ? 9
      : group === 'private_chat' && key === 'quiet_cue' ? 3 : 0;

    // Collapsible word-list / JSON drawer
    const isListDrawer = type === 'list' && !['group_allowlist', 'proactive_users'].includes(key);
    if (isListDrawer || key === 'typo_homophones') {
      const countBadge = badge('', '');
      const updateCount = val => {
        if (isListDrawer) {
          countBadge.textContent = `${Array.isArray(val) ? val.length : 0} 项`;
        } else {
          try {
            const parsed = JSON.parse(val || '{}');
            countBadge.textContent = `${Object.keys(parsed || {}).length} 组`;
          } catch {
            countBadge.textContent = 'JSON';
          }
        }
      };
      updateCount(value);
      const innerControl = isListDrawer
        ? tagInput(Array.isArray(value) ? value : [], title, next => { updateCount(next); change(next); }, inputId)
        : Object.assign(textInput(value, title, next => { updateCount(next); change(next); }, { multiline: true, rows: 6 }), { id: inputId });
      const drawer = element('details', {
        className: 'word-drawer',
        open: state.openDrawers.has(id),
        ontoggle: event => {
          if (event.target.open) state.openDrawers.add(id);
          else state.openDrawers.delete(id);
        },
      },
      element('summary', {},
        element('span', { className: 'word-drawer-head' }, element('span', {}, title), countBadge),
        element('span', { className: 'word-drawer-arrow', 'aria-hidden': 'true' }, '▸')),
      element('div', { className: 'word-drawer-body' }, help, innerControl));
      return element('div', { id, className: 'setting-row setting-row-drawer' }, drawer);
    }

    // Full-width block items: allowlist pickers & long prompt editors
    if (key === 'group_allowlist') {
      const control = element('div', { className: 'stack' });
      function draw() {
        const selected = state.draft.general.group_allowlist;
        const groups = [...new Map((state.status?.discovered_groups || []).map(item => [item.group_id, item])).values()];
        function update(next) { change(next); draw(); }
        const checkboxes = groups.map(({ group_id: groupId }) => toggle(selected.includes(groupId), groupId, checked => {
          update(checked ? [...selected, groupId] : selected.filter(item => item !== groupId));
          [...control.querySelectorAll('input[type="checkbox"]')].find(input => input.parentNode.textContent === groupId)?.focus();
        }));
        control.replaceChildren(tagInput(selected, title, update, inputId),
          element('small', {}, checkboxes.length ? '勾选已发现的群，留空表示允许所有群。' : '群聊有新活动后可直接勾选，留空表示允许所有群。'),
          checkboxes.length ? element('div', { className: 'check-row' }, checkboxes) : document.createTextNode(''));
      }
      draw();
      return element('div', { id, className: 'setting-row setting-row-block' },
        element('div', { className: 'setting-meta' }, element('label', { className: 'field-label', htmlFor: inputId }, title), help),
        control);
    }
    if (group === 'private_chat' && key === 'proactive_users') {
      const control = element('div', { className: 'stack' });
      const users = [...new Map(Object.values(state.privateStatus?.sessions || {}).filter(item => item.user_id)
        .map(item => [item.user_id, item])).values()];
      function draw() {
        const selected = state.draft.private_chat.proactive_users ?? value;
        function update(next) { change(next); draw(); }
        const checkboxes = users.map((item, index) => {
          const userId = item.user_id;
          const checkboxId = `${inputId}-user-${index}`;
          const checkbox = toggle(selected.includes(userId), privateName(item), checked => {
            update(checked ? [...selected, userId] : selected.filter(id => id !== userId));
            $(checkboxId)?.focus();
          }, checkboxId);
          checkbox.title = userId.length > 16 ? `${userId.slice(0, 8)}…${userId.slice(-4)}` : userId;
          return checkbox;
        });
        control.replaceChildren(tagInput(selected, title, update, inputId),
          element('small', {}, checkboxes.length ? '勾选已发现的私聊对象，或手动输入用户 ID。' : '私聊有新活动后可直接勾选对象。'),
          checkboxes.length ? element('div', { className: 'check-row' }, checkboxes) : null);
      }
      draw();
      return element('div', { id, className: 'setting-row setting-row-block' },
        element('div', { className: 'setting-meta' }, element('label', { className: 'field-label', htmlFor: inputId }, title), help),
        control);
    }
    if (promptRows) {
      const editor = textInput(value, title, change, { multiline: true, rows: promptRows });
      editor.id = inputId;
      return element('div', { id, className: 'setting-row setting-row-block' },
        element('div', { className: 'setting-row-head' },
          element('div', { className: 'setting-meta' }, element('label', { className: 'field-label', htmlFor: inputId }, title), help),
          button('恢复默认', () => { editor.value = spec.default; change(spec.default); }, 'small')),
        editor);
    }

    // Standard horizontal setting row: left meta, right control
    let control;
    if (['decision_provider_id', 'provider_id', 'scout_provider_id', 'proactive_thought_provider_id'].includes(key)) {
      const emptyProviderLabel = {
        scout_provider_id: '不启用联网搜索模型',
        proactive_thought_provider_id: '跟随主动 / 当前会话模型',
      }[key] || '跟随默认 / 当前会话模型';
      const providers = new Map([['', emptyProviderLabel]]);
      for (const provider of state.status?.providers || []) providers.set(provider.id, provider.model ? `${provider.id} · ${provider.model}` : provider.id);
      if (!providers.has(value)) providers.set(value, `${value}（当前未加载）`);
      control = select(value, [...providers], title, change, inputId);
    } else if (key === 'persona_id') {
      const personas = new Map([['', '跟随默认 / 当前会话人格']]);
      for (const persona of state.status?.personas || []) personas.set(persona.id, persona.name || persona.id);
      if (value && !personas.has(value)) personas.set(value, `${value}（当前未加载）`);
      control = select(value, [...personas], title, change, inputId);
    } else if (key === 'decision_bias') {
      let selected = value;
      control = element('div', { className: 'segment', role: 'group', 'aria-label': title });
      control.append(...spec.options.map(option => element('button', { className: 'button small', type: 'button',
        'aria-pressed': String(selected === option), onclick: () => {
          selected = option;
          [...control.children].forEach((item, index) => item.setAttribute('aria-pressed', String(spec.options[index] === selected)));
          change(option);
        } }, label(option))));
    } else if (type === 'bool') {
      control = switchControl(value, title, change, inputId, false);
    } else if (key in sliders) {
      control = slider(value, title, change, sliders[key], inputId, boundedSliders.has(key), key);
    } else if (type === 'float' || type === 'int') {
      control = numberInput(value, title, change, { integer: type === 'int', id: inputId });
    } else if (['active_start_time', 'active_end_time', 'quiet_start_time', 'quiet_end_time',
      'proactive_active_start_time', 'proactive_active_end_time'].includes(key)) {
      control = element('input', {
        id: inputId, type: 'time', value: value || spec.default, 'aria-label': title,
        onchange: event => { if (event.target.value) change(event.target.value); },
      });
    } else if (spec.options) {
      control = select(value, spec.options.map(option => [option, labelFor(key, option)]), title, change, inputId);
    } else {
      control = textInput(key === 'separator' ? JSON.stringify(value).slice(1, -1) : value, title, text => {
        if (key === 'separator') text = text.replace(/\\(n|r|t|\\)/g, (_, char) => ({ n: '\n', r: '\r', t: '\t', '\\': '\\' })[char]);
        change(text);
      }, { multiline: false });
      control.id = inputId;
    }
    const labelForId = control.id === inputId || control.querySelector?.(`#${inputId}`) ? inputId : null;
    return element('div', { id, className: 'setting-row' },
      element('div', { className: 'setting-meta' },
        element('label', { className: 'field-label', htmlFor: labelForId }, title),
        help),
      element('div', { className: 'setting-control' }, control));
  }
  function settingsCard(title, group, keys, description, { masterSwitch = null, extraBanner = null } = {}) {
    let headerAction = null;
    let collapsed = false;
    let bodyKeys = keys;
    if (masterSwitch && state.schema?.[group]?.items?.[masterSwitch]) {
      const spec = state.schema[group].items[masterSwitch];
      const current = state.draft?.[group]?.[masterSwitch] !== undefined ? state.draft[group][masterSwitch] : spec.default;
      const masterId = `config-${group}-${masterSwitch}`;
      const sw = switchControl(current, spec.description || title, next => {
        setValue(group, masterSwitch, next);
        cardNode.classList.toggle('is-collapsed', !next);
      }, `${masterId}-input`, true);
      sw.id = masterId;
      headerAction = sw;
      collapsed = !current;
      bodyKeys = keys.filter(k => k !== masterSwitch);
    }
    const cardNode = card(title,
      [extraBanner, element('div', { className: 'settings-list' }, bodyKeys.map(key => setting(group, key)))],
      headerAction, description, { collapsed });
    return cardNode;
  }
  function livePreview(endpoint, getBody, display, output) {
    let timer;
    let version = 0;
    return function schedule() {
      const current = ++version;
      clearTimeout(timer);
      timer = setTimeout(async () => {
        if (!output.isConnected) return;
        output.setAttribute('aria-busy', 'true');
        try {
          const result = await api(endpoint, getBody());
          if (output.isConnected && current === version) output.replaceChildren(display(result));
        } catch (error) {
          if (output.isConnected && current === version) output.replaceChildren(empty(error.message,
            button('重试', schedule, 'small')));
        } finally {
          if (current === version) output.setAttribute('aria-busy', 'false');
        }
      }, 240);
    };
  }

  function simulator() {
    const sim = state.sim;
    const interestWords = state.draft.rhythm.interest_words;
    const output = element('div', { className: 'sim-result', role: 'status' }, element('small', {}, '正在试算…'));
    const schedule = livePreview('probability/simulate', () => {
      const { text, question, interest, last_reply_minutes: ageMinutes, ...scenario } = sim;
      const word = interest ? state.draft.rhythm.interest_words[0] : '';
      const body = [text, word].filter(Boolean).join(' ');
      const payload = { ...scenario, text: body + (question && !/[?？]/.test(body) ? '？' : ''), config: patch() };
      if (ageMinutes > 0) payload.last_reply_age = ageMinutes * 60;
      return payload;
    }, ({ breakdown: value }) => element('div', {},
      element('div', { className: 'sim-total' }, element('strong', {}, percent(value.probability)),
        badge(value.blocked ? label(value.blocked) : '最终概率', value.blocked ? 'warn' : 'good')),
      breakdown(value)), output);
    const change = key => value => { sim[key] = value; schedule(); };
    const switches = element('div', { className: 'check-row' }, toggle(sim.question, '疑问句', change('question')),
      toggle(sim.strong, '强触发', change('strong')));
    const interest = toggle(sim.interest && interestWords.length > 0, '命中首个兴趣词', change('interest'));
    const interestBox = interest.querySelector('input');
    interestBox.disabled = !interestWords.length;
    switches.append(interest);
    updatePreview = () => {
      const hasWords = state.draft.rhythm.interest_words.length > 0;
      interestBox.disabled = !hasWords;
      interestBox.checked = hasWords && sim.interest;
      schedule();
    };
    schedule();
    return card('实时概率模拟器', [element('div', { className: 'field-grid' },
      field('模拟消息', textInput(sim.text, '模拟消息', change('text')), null, true),
      element('div', { className: 'field wide' }, switches),
      [['after_turns_left', '剩余提升轮数'], ['last_reply_minutes', '距上次回复（分钟）'], ['density_count', '窗口内回复数'], ['fatigue_streak', '连续回复轮数'], ['multiplier', '过滤倍率']]
        .map(([key, title]) => field(title, numberInput(sim[key], title, change(key),
          { integer: !['multiplier', 'last_reply_minutes'].includes(key), max: key === 'density_count' ? 10000 : undefined })))), output],
    null, '使用当前配置草稿和核心引擎试算');
  }

  function subtabBar(ariaLabel, tabs, current, onSelect) {
    return element('div', { className: 'subtabs', role: 'tablist', 'aria-label': ariaLabel },
      tabs.map(([key, title]) => element('button', {
        type: 'button', className: 'subtab', role: 'tab', 'aria-selected': String(current === key),
        onclick: () => { onSelect(key); render(); },
      }, title)));
  }

  const rhythmTabMap = {
    core: ['decision_provider_id', 'decision_bias', 'decision_context_limit', 'decision_timeout', 'base_probability',
      'candidate_cooldown', 'after_reply_probability', 'after_reply_minutes', 'after_reply_decay_minutes',
      'after_reply_turns', 'idle_boost', 'idle_boost_minutes'],
    quality: ['quality_enabled', 'question_boost', 'water_penalty', 'content_boost', 'content_min_chars',
      'water_words', 'question_words', 'interest_words', 'interest_boost'],
    pacing: ['fatigue_enabled', 'fatigue_reset_seconds', 'fatigue_light', 'fatigue_medium', 'fatigue_heavy',
      'fatigue_light_penalty', 'fatigue_medium_penalty', 'fatigue_heavy_penalty', 'fatigue_closing_probability',
      'density_enabled', 'density_window', 'density_max_replies', 'density_soft_ratio',
      'frequency_enabled', 'frequency_window', 'frequency_min_messages', 'frequency_target',
      'frequency_decrease_factor', 'frequency_increase_factor',
      'silence_enabled', 'silence_after', 'silence_seconds', 'silence_messages'],
  };
  function rhythmPage() {
    const tabs = [
      ['core', '基础与回复后'],
      ['quality', '质量与词库'],
      ['pacing', '疲劳、密度与静默'],
    ];
    let body;
    if (state.rhythmTab === 'quality') {
      body = element('div', { className: 'stack' },
        settingsCard('消息质量评分', 'rhythm', ['quality_enabled', 'question_boost', 'water_penalty', 'content_boost',
          'content_min_chars'], '根据消息长度、是否发问或水消息动态微调触发概率。', { masterSwitch: 'quality_enabled' }),
        settingsCard('词库与兴趣词', 'rhythm', ['interest_boost', 'interest_words', 'water_words', 'question_words'],
          '点击下方词库条目可展开增删词条。'));
    } else if (state.rhythmTab === 'pacing') {
      body = element('div', { className: 'stack' },
        settingsCard('对话疲劳', 'rhythm', ['fatigue_enabled', 'fatigue_reset_seconds', 'fatigue_light', 'fatigue_medium',
          'fatigue_heavy', 'fatigue_light_penalty', 'fatigue_medium_penalty', 'fatigue_heavy_penalty', 'fatigue_closing_probability'],
        '连续回复多轮后逐步降低插话意愿，避免刷屏。', { masterSwitch: 'fatigue_enabled' }),
        settingsCard('回复密度', 'rhythm', ['density_enabled', 'density_window', 'density_max_replies', 'density_soft_ratio'],
          '限制时间窗口内的最大回复频次。', { masterSwitch: 'density_enabled' }),
        settingsCard('本地频率自调节', 'rhythm', ['frequency_enabled', 'frequency_window', 'frequency_min_messages',
          'frequency_target', 'frequency_decrease_factor', 'frequency_increase_factor'],
        '根据近期群聊回复占比自动收放频率。', { masterSwitch: 'frequency_enabled' }),
        settingsCard('拟人静默', 'rhythm', ['silence_enabled', 'silence_after', 'silence_seconds', 'silence_messages'],
          '连续活跃后主动安静一段时间，更像真人作息。', { masterSwitch: 'silence_enabled' }));
    } else {
      body = element('div', { className: 'stack' },
        settingsCard('决策模型与基础概率', 'rhythm', ['decision_provider_id', 'decision_bias', 'decision_context_limit',
          'decision_timeout', 'base_probability', 'candidate_cooldown'], '控制读空气小模型与群聊基础响应意愿。'),
        settingsCard('回复后概率提升与衰减', 'rhythm', ['after_reply_probability', 'after_reply_minutes',
          'after_reply_decay_minutes', 'after_reply_turns', 'idle_boost', 'idle_boost_minutes'],
        '回复后先在维持时间内保持高概率，随后平滑衰减回基础概率；长时间未发言时也会自动回暖。'),
        simulator());
    }
    return element('div', { className: 'stack' },
      subtabBar('读空气与节奏分组', tabs, state.rhythmTab, key => { state.rhythmTab = key; }),
      body);
  }
  function filtersPage() {
    return element('div', { className: 'stack' },
      settingsCard('群聊范围与上下文', 'general', ['enabled', 'group_allowlist', 'reply_context_limit', 'cache_limit', 'cache_ttl',
        'livingmemory_enabled', 'livingmemory_timing', 'livingmemory_top_k'], '控制群聊增强总开关、生效群与上下文读取范围。', { masterSwitch: 'enabled' }),
      settingsCard('表情包、纯图与提及策略', 'filters', ['emoji_filter_enabled', 'emoji_probability_decay',
        'media_policy', 'media_multiplier', 'at_others_policy', 'at_others_multiplier',
        'directed_dialogue_multiplier', 'inferred_dialogue_multiplier', 'ignore_at_all', 'at_all_policy'],
      '区分纯图/表情包、@他人、群友定向对话与 @全体成员时的概率权重。'),
      settingsCard('消息过滤与强触发', 'filters', ['command_filter', 'refusal_cooldown', 'trigger_words',
        'blacklist_words', 'user_blacklist', 'refusal_words', 'command_prefixes', 'command_words'],
      '强触发词与黑名单词均区分大小写，按子串匹配，范围仅限用户原始消息文本。'),
      settingsCard('Smart 并发合并', 'filters', ['smart_enabled', 'smart_wait', 'smart_max_batch'],
        '群友短时间连发多条消息时合并为一批处理，避免重复回复。', { masterSwitch: 'smart_enabled' }),
      settingsCard('戳一戳处理（仅 QQ/aiocqhttp）', 'filters', ['poke_mode', 'poke_bot_skip_probability',
        'poke_bot_probability_boost', 'poke_reverse_probability'], '配置群聊戳一戳的响应与反戳概率。'));
  }
  const styleTabMap = {
    segment: ['enabled', 'scope', 'max_segments', 'force_split_symbols', 'min_length', 'max_length',
      'allow_exceed_max', 'hard_max_limit', 'merge_short_tail', 'short_tail_threshold', 'split_symbols',
      'keep_symbol', 'discard_symbols', 'extend_trailing_symbols', 'protect_paired_symbols', 'skip_structured_list',
      'delay_type', 'fixed_delay', 'random_delay_min', 'random_delay_max', 'per_char_delay', 'skip_longer_than', 'exclude_keywords'],
    humanize: ['typing_enabled', 'typing_speed', 'typing_max_delay',
      'emotion_enabled', 'emotion_happy_words', 'emotion_sad_words', 'emotion_angry_words', 'emotion_negations',
      'typo_enabled', 'typo_rate', 'typo_homophones', 'typo_min_length', 'typo_min_chinese_chars', 'typo_min_count', 'typo_max_count',
      'dedupe_enabled', 'dedupe_threshold', 'dedupe_recent'],
  };
  function stylePage() {
    const conflicts = state.status?.segment_conflicts || [];
    const conflictBanner = state.draft?.segment?.enabled && conflicts.length
      ? element('div', { className: 'notice', 'data-kind': 'error', style: 'margin:0 0 12px' },
        `检测到同时开启了：${conflicts.join('、')}。建议只保留一个分段开关，避免重复分段。`)
      : null;
    const tabs = [
      ['segment', '智能分段'],
      ['humanize', '拟人细节'],
    ];
    let body;
    if (state.styleTab === 'humanize') {
      body = element('div', { className: 'stack' },
        settingsCard('短打字延迟（单段回复生效）', 'style', ['typing_enabled', 'typing_speed', 'typing_max_delay'],
          '触发内置多段回复时会自动跳过此处延迟，避免与分段间隔叠加。', { masterSwitch: 'typing_enabled' }),
        settingsCard('情绪追踪', 'style', ['emotion_enabled', 'emotion_happy_words', 'emotion_sad_words', 'emotion_angry_words', 'emotion_negations'],
          '识别群聊氛围变化并注入给模型参考。', { masterSwitch: 'emotion_enabled' }),
        settingsCard('同音错别字', 'style', ['typo_enabled', 'typo_rate', 'typo_min_length', 'typo_min_chinese_chars',
          'typo_min_count', 'typo_max_count', 'typo_homophones'],
        '低概率模拟真人打字手滑；同音替换表使用 JSON（键为单字，值为候选字数组）。', { masterSwitch: 'typo_enabled' }),
        settingsCard('相似度去重', 'style', ['dedupe_enabled', 'dedupe_threshold', 'dedupe_recent'],
          '拦截与近期发言过于重复的回复内容。', { masterSwitch: 'dedupe_enabled' }));
    } else {
      body = element('div', { className: 'stack' },
        settingsCard('智能分段总控与长度策略', 'segment', ['enabled', 'scope', 'max_segments', 'min_length', 'max_length',
          'allow_exceed_max', 'hard_max_limit', 'merge_short_tail', 'short_tail_threshold'],
        '内置本地规则分段发送（保留模型换行分段，自动保护代码块/URL/表情标签，可随时一键关闭）。',
        { masterSwitch: 'enabled', extraBanner: conflictBanner }),
        settingsCard('断句符号与保护规则', 'segment', ['keep_symbol', 'extend_trailing_symbols', 'protect_paired_symbols',
          'skip_structured_list', 'force_split_symbols', 'split_symbols', 'discard_symbols'],
        '控制哪些标点触发分段、是否保留标点以及特殊结构保护。'),
        settingsCard('分段延迟与跳过条件', 'segment', ['delay_type', 'fixed_delay', 'random_delay_min', 'random_delay_max',
          'per_char_delay', 'skip_longer_than', 'exclude_keywords'],
        '设置每段之间的打字节奏延迟与不触发分段的排除条件。'));
    }
    return element('div', { className: 'stack' },
      subtabBar('拟人表达分组', tabs, state.styleTab, key => { state.styleTab = key; }),
      body);
  }

  function privateName(item, session = '') {
    return item?.display_name || item?.alias || item?.target_name || item?.nickname || item?.user_id || session || '—';
  }

  let loadingPrivate = false;
  let privateRefreshPending = false;
  const privateBusy = () => loadingPrivate || state.privateBusy || state.privateActionBusy.size > 0;
  async function refreshPrivate({ background = false } = {}) {
    if (privateBusy()) return;
    loadingPrivate = true;
    const previousSnapshot = state.privateStatus;
    const previousError = state.errors.private;
    try {
      state.privateStatus = await api('private/status');
      delete state.errors.private;
    } catch (error) {
      state.errors.private = `无法读取私聊状态：${error.message}`;
    } finally {
      loadingPrivate = false;
      privateRefreshPending ||= previousError !== state.errors.private ||
        JSON.stringify(previousSnapshot) !== JSON.stringify(state.privateStatus);
      const editing = content.contains(document.activeElement) && document.activeElement.matches('input, textarea, select');
      if (state.page === 'private' && (!background || (privateRefreshPending && !editing))) {
        const drawerOpen = content.querySelector('details[data-proactive-materials]')?.open;
        render();
        const drawer = content.querySelector('details[data-proactive-materials]');
        if (drawer && drawerOpen) drawer.open = true;
      }
    }
  }

  async function runPrivateAction(item, action, title) {
    if (privateBusy()) return;
    const { session } = item;
    const name = privateName(item, session);
    state.privateActionBusy.add(session);
    render();
    try {
      if (action === 'reset' && !(await confirmDialog(`确认重置「${name}」的私聊运行状态？`,
        { title: '重置私聊状态', confirmText: '重置', danger: true }))) return;
      const response = await api('private/action', { session, action });
      state.privateStatus = response.status;
      delete state.errors.private;
      notice(`已${title}「${name}」的私聊运行状态`);
    } catch (error) {
      notice(error.message, 'error');
    } finally {
      state.privateActionBusy.delete(session);
      if (state.page === 'private') render();
    }
  }

  async function triggerPrivateProactive(dryRun) {
    const session = state.privateSession;
    if (!session || privateBusy()) return;
    state.privateBusy = true;
    render();
    let requested = false;
    try {
      const name = privateName(state.privateStatus?.sessions?.[session], session);
      if (!dryRun && !(await confirmDialog(`将使用已保存配置向「${name}」立即发送一条私聊消息。试发将跳过暂停与深夜作息限制，确认发送？`,
        { title: '立即试发一条', confirmText: '确认发送', danger: true }))) return;
      requested = true;
      const response = await api('proactive/trigger', { session, dry_run: dryRun, force: true });
      state.privateResult = { session, result: response.result };
    } catch (error) {
      state.privateResult = { session, result: { status: 'failed', error: error.message } };
      notice(error.message, 'error');
    } finally {
      state.privateBusy = false;
      if (requested) await refreshPrivate();
      else if (state.page === 'private') render();
    }
  }

  const privateFields = {
    basics: ['enabled', 'excluded_platforms', 'allowlist', 'blacklist', 'allowlist_only', 'command_filter', 'command_prefixes', 'command_words'],
    rhythm: ['aggregate_enabled', 'smart_debounce', 'aggregate_wait', 'aggregate_max_wait', 'aggregate_max', 'separator',
      'include_sender', 'include_timestamp', 'style_enabled', 'share_group_context', 'share_group_context_limit'],
    emoji: ['emoji_policy', 'emoji_react_replies', 'emoji_react_cooldown', 'emoji_react_id', 'poke_enabled', 'poke_reverse_probability'],
    quiet: ['time_gap_enabled', 'time_gap_minutes', 'quiet_enabled', 'quiet_start_time', 'quiet_end_time', 'quiet_cue'],
    proactive: ['proactive_enabled', 'proactive_users', 'proactive_mode', 'proactive_thought_provider_id',
      'proactive_daily_max', 'proactive_min_interval_hours', 'proactive_max_interval_hours',
      'proactive_idle_min_minutes', 'proactive_idle_max_hours', 'proactive_max_consecutive_unanswered',
      'proactive_unanswered_backoff_factor', 'proactive_active_start_time',
      'proactive_active_end_time', 'proactive_trigger_probability', 'proactive_use_recent_context', 'proactive_use_livingmemory',
      'proactive_use_live_feeds', 'proactive_topics', 'proactive_prompt'],
  };
  const privateTabMap = {
    interaction: [...privateFields.basics, ...privateFields.rhythm, ...privateFields.emoji, 'ignore_emoji'],
    companion: [...privateFields.quiet, ...privateFields.proactive],
  };

  function privateEligibility(item) {
    const eligible = item.proactive_eligible ?? item.eligible;
    return [label(eligible ? 'ok' : item.proactive_reason ?? item.reason), eligible ? 'good' : 'warn'];
  }

  function proactiveResultView(result) {
    const scoutItems = result?.scout_items || [];
    const feedItems = result?.feed_items || [];
    const thought = result?.thought;
    const thoughtDrawer = thought && element('details', { 'data-proactive-thought': '' },
      element('summary', {}, `查看心念层判断（${thought.decision === 'silent' ? '保持安静' : '决定开口'} · ${label(thought.kind)}）`),
      element('ul', {},
        element('li', {}, `判断理由：${thought.reason || '—'}`),
        element('li', {}, `切入锚点：${thought.anchor || '—'}`),
        element('li', {}, `切入角度：${thought.angle || '—'}`)));
    const skipMessage = result?.reason === 'thought_silent'
      ? '心念层判断此刻不宜打扰，已安静跳过，未调用主模型且不计入当日次数。'
      : '模型判断本轮无合适话题，已自主跳过（SKIP），未发送且不计入当日次数。';
    const materialsDrawer = (scoutItems.length || feedItems.length) ? element('details', { 'data-proactive-materials': '' },
      element('summary', {}, `查看本次命中的冲浪素材（侦察 ${scoutItems.length} 条 · 榜单 ${feedItems.length} 条）`),
      scoutItems.length > 0 && element('div', {}, element('small', {}, '联网侦察：'),
        element('ul', {}, scoutItems.map(item => element('li', {}, item)))),
      feedItems.length > 0 && element('div', {}, element('small', {}, '实时榜单（过滤后）：'),
        element('ul', {}, feedItems.map(item => element('li', {}, item))))) : null;
    return element('div', { className: 'stack', role: 'status' },
      element('div', { className: 'actions' },
        badge(label(result?.status || result?.reason || 'ok'), result?.status === 'failed' ? 'bad' : (result?.status === 'skipped' || result?.skipped) ? 'warn' : 'good'),
        result?.mode && badge(label(result.mode)),
        badge(`人格：${result?.persona_name || '未加载'}`, result?.persona_name ? 'good' : 'warn'),
        result?.opener_kind && badge(`开场：${label(result.opener_kind)}`),
        result?.memory_count > 0 && badge(`LivingMemory ${result.memory_count} 条`, 'good'),
        result?.has_profile && badge('含用户档案', 'good'),
        result?.group_context_count > 0 && badge(`群聊背景 ${result.group_context_count} 条`),
        result?.scout_status && result.scout_status !== 'disabled' && badge(
          result.scout_status === 'ok' ? `联网侦察 ${scoutItems.length} 条` : '联网侦察未命中',
          result.scout_status === 'ok' ? 'good' : 'warn')),
      result?.reason && element('small', {}, label(result.reason)),
      result?.topic_hint && element('small', {}, `方向：${result.topic_hint}`),
      element('pre', { className: 'prompt-output', tabIndex: 0 },
        result?.status === 'skipped' && !result?.content
          ? skipMessage
          : typeof result === 'string' ? result : result?.content || result?.error || JSON.stringify(result, null, 2)),
      thoughtDrawer, materialsDrawer);
  }

  function formatNextSchedule(ts) {
    if (!ts) return '';
    const scheduled = new Date(ts * 1000);
    const today = new Date();
    const pad = value => String(value).padStart(2, '0');
    const clock = `${pad(scheduled.getHours())}:${pad(scheduled.getMinutes())}`;
    const isToday = scheduled.getFullYear() === today.getFullYear()
      && scheduled.getMonth() === today.getMonth() && scheduled.getDate() === today.getDate();
    return isToday ? clock : `${pad(scheduled.getMonth() + 1)}/${pad(scheduled.getDate())} ${clock}`;
  }

  function privatePage() {
    privateRefreshPending = false;
    const snapshot = state.privateStatus;
    const sessions = Object.entries(snapshot?.sessions || {}).map(([session, item]) => ({ ...item, session }));
    if (!sessions.some(item => item.session === state.privateSession)) state.privateSession = sessions[0]?.session || '';
    const settings = state.config?.private_chat;
    const busy = privateBusy();
    const quietStatus = !settings?.quiet_enabled ? '已关闭' : !snapshot ? '—' : snapshot.in_quiet_hours ? '深夜软提示中' : '正常时段';
    const stats = [['已发现私聊对象', snapshot ? sessions.length : '—'], ['私聊增强', settings?.enabled ? '已开启' : '已关闭'],
      ['深夜软作息', quietStatus], ['今日私聊主动', snapshot?.today_proactive_total ?? '—']];
    const tabs = [['sessions', '会话与状态'], ['interaction', '节奏与交互'], ['companion', '作息与主动陪伴']];
    const tabBar = element('div', { className: 'subtabs', role: 'tablist', 'aria-label': '私聊陪伴' }, tabs.map(([key, title]) =>
      element('button', { type: 'button', className: 'subtab', role: 'tab', 'aria-selected': String(state.privateTab === key),
        onclick: () => { state.privateTab = key; render(); } }, title)));
    const refresh = () => button('刷新状态', () => void refreshPrivate(), 'small', busy);
    let body;
    if (state.privateTab === 'interaction') {
      body = element('div', { className: 'stack' },
        settingsCard('基础范围与过滤', 'private_chat', privateFields.basics, '控制私聊增强总开关、平台排除、白黑名单与指令过滤。', { masterSwitch: 'enabled' }),
        settingsCard('连发防抖与上下文展示', 'private_chat', privateFields.rhythm, '控制私聊连发合并、跨群记忆共享与拟人表达开关。'),
        settingsCard('纯表情包与戳一戳', 'private_chat', privateFields.emoji, '配置纯表情包处理与私聊戳一戳互动。'));
    } else if (state.privateTab === 'companion') {
      const selected = sessions.find(item => item.session === state.privateSession);
      const selection = select(state.privateSession, sessions.length ? sessions.map(item =>
        [item.session, `${privateName(item, item.session)} · ${privateEligibility(item)[0]}`]) : [['', '暂无已发现私聊会话']],
      '试发目标私聊会话', value => { state.privateSession = value; render(); });
      selection.disabled = busy || !sessions.length;
      const controls = element('div', { className: 'actions' },
        button('生成预览（不发送）', () => void triggerPrivateProactive(true), 'primary small', busy || !state.privateSession),
        button('立即试发一条', () => void triggerPrivateProactive(false), 'small danger', busy || !state.privateSession));
      const result = state.privateResult?.session === state.privateSession ? state.privateResult.result : null;
      const resultView = result ? proactiveResultView(result) : empty('选择私聊会话后可预览生成内容和参考素材。');
      const records = (snapshot?.proactive_records || []).slice(0, 10);
      body = element('div', { className: 'stack' },
        card('私聊主动预览与试发', element('div', { className: 'stack' },
          field('目标私聊会话', selection),
          selected?.next_proactive_ts ? element('small', {}, `下次预计找你：${formatNextSchedule(selected.next_proactive_ts)}`) : null,
          controls,
          element('small', {}, '预览与试发均使用已保存的配置。'),
          state.privateBusy ? element('p', { role: 'status' }, '正在处理…') : resultView), refresh()),
        settingsCard('时间感与深夜软作息', 'private_chat', privateFields.quiet, '根据久未联系时长与深夜时段自动注入时间感软提示。'),
        settingsCard('私聊主动陪伴规则', 'private_chat', privateFields.proactive, '配置私聊主动冒泡对象、频率节奏与素材来源。', { masterSwitch: 'proactive_enabled' }),
        card('最近私聊主动记录', records.length ? table(['时间', '对象', '话题', '内容', '结果', '错误'], records.map(record =>
          row(element('span', { className: 'col-time' }, dateTime(record.timestamp)),
            element('span', { className: 'col-session', title: record.session }, shortId(privateName(record, record.session))),
            element('div', { className: 'col-topic', title: record.topic_hint || undefined }, shortTopic(record.topic_hint)),
            element('div', { className: 'col-content' }, record.content || '—'),
            element('span', { className: 'col-status' }, badge(label(record.status), record.status === 'failed' ? 'bad' : record.status === 'sent' ? 'good' : record.status === 'skipped' ? 'warn' : '')),
            element('span', { className: 'col-error' }, record.error || '—')))) : empty(snapshot ? '暂无私聊主动记录。' : '尚未读取私聊主动记录。'),
        null, '按时间倒序显示最近 10 条'));
    } else {
      const traces = (snapshot?.traces || []).slice(0, 30);
      body = element('div', { className: 'stack' },
        card('已发现私聊会话', sessions.length ? table(['对象', '平台', '情绪', '最近发言', '主动状态', '操作'], sessions.map(item => {
          const action = item.paused ? 'resume' : 'pause';
          const title = item.paused ? '恢复' : '暂停';
          return row(element('div', {}, element('strong', { title: item.user_id || item.session }, privateName(item, item.session)),
            item.alias && element('div', {}, element('small', {}, `称呼：${item.alias}`)),
            item.note && element('div', {}, element('small', {}, `备注：${item.note}`))), item.platform || '—', item.emotion || '平静',
          dateTime(item.last_human_ts || item.last_seen), element('div', {}, badge(...privateEligibility(item)),
            Boolean(item.next_proactive_ts) && element('div', {}, element('small', {}, `下次预计：${formatNextSchedule(item.next_proactive_ts)}`))),
          element('div', { className: 'actions' },
            button(title, () => void runPrivateAction(item, action, title), 'small', busy),
            button('重置', () => void runPrivateAction(item, 'reset', '重置'), 'small danger', busy)));
        })) : empty(snapshot ? '有新的私聊活动后，会话会显示在这里。' : '尚未读取私聊会话。'), refresh()),
        card('最近私聊记录流', traces.length ? table(['时间', '对象', '消息摘要', '批数', '状态', '说明'], traces.map(trace =>
          row(dateTime(trace.timestamp), privateName(trace, trace.session), element('div', { className: 'trace-text' }, trace.preview || '—'),
            trace.batch_size ?? '—', badge(label(trace.outcome), trace.outcome === 'reply_error' ? 'bad' :
              ['replied', 'poke_replied', 'emoji_reacted'].includes(trace.outcome) ? 'good' : 'warn'), label(trace.detail))))
          : empty(snapshot ? '暂无私聊记录。' : '尚未读取私聊记录。')));
    }
    return element('div', { className: 'stack' },
      element('div', { className: 'stats' }, stats.map(([title, value]) =>
        element('div', { className: 'card stat' }, element('small', {}, title), element('strong', {}, value)))), tabBar,
      state.errors.private && empty(state.errors.private, button('重试', () => void refreshPrivate(), 'small', busy)), body);
  }

  let loadingProactive = false;
  async function refreshProactive() {
    if (loadingProactive || state.proactiveBusy) return;
    loadingProactive = true;
    try {
      state.proactive = await api('proactive/status');
      delete state.errors.proactive;
    } catch (error) {
      state.errors.proactive = `无法读取主动聊天状态：${error.message}`;
    } finally {
      loadingProactive = false;
      if (state.page === 'proactive') render();
    }
  }
  async function triggerProactive(dryRun) {
    const session = state.proactiveSession;
    if (!session || state.proactiveBusy || loadingProactive) return;
    state.proactiveBusy = true;
    render();
    try {
      if (!dryRun) {
        const target = state.proactive?.sessions?.[session];
        const name = target?.target_name || target?.group_id || target?.user_id || session;
        if (!(await confirmDialog(`将使用已保存配置向「${name}」立即发送一条主动消息。确认发送？`,
          { title: '立即试发一条', confirmText: '确认发送', danger: true }))) return;
      }
      const response = await api('proactive/trigger', { session, dry_run: dryRun, force: true });
      state.proactive = response.status;
      state.proactiveResult = { session, result: response.result };
      delete state.errors.proactive;
    } catch (error) {
      state.proactiveResult = { session, result: { status: 'failed', error: error.message } };
      notice(error.message, 'error');
    } finally {
      state.proactiveBusy = false;
      if (state.page === 'proactive') render();
    }
  }
  const proactiveTabMap = {
    preview: ['provider_id', 'persona_id'],
    rules: ['enabled', 'daily_max', 'min_interval_hours', 'active_start_time', 'active_end_time', 'active_start_hour', 'active_end_hour',
      'idle_min_minutes', 'idle_max_hours', 'max_consecutive_unanswered', 'check_interval_minutes', 'trigger_probability',
      'target_groups', 'allow_private', 'target_private_users', 'use_recent_context', 'use_livingmemory'],
    feeds: ['use_live_feeds', 'feed_sources', 'custom_rss_urls', 'feed_prefer_keywords', 'feed_exclude_keywords',
      'scout_provider_id', 'scout_enable_x_search', 'scout_enable_web_search', 'scout_include_x',
      'scout_replace_live_feeds', 'scout_sources', 'scout_prompt'],
    prompts: ['prompt', 'feed_prompt', 'topics'],
  };
  function proactivePage() {
    const snapshot = state.proactive;
    const sessions = Object.entries(snapshot?.sessions || {}).filter(([, target]) => !target.is_private);
    if (!sessions.some(([session]) => session === state.proactiveSession)) {
      state.proactiveSession = sessions[0]?.[0] || '';
    }
    const groupTodayTotal = snapshot?.group_today_total ?? (snapshot ? sessions.reduce((sum, [, target]) => sum + (target.daily_count ?? 0), 0) : '—');
    const stats = [['今日群聊已发', groupTodayTotal],
      ['每群每日上限', state.config?.proactive?.daily_max ?? state.schema?.proactive?.items?.daily_max?.default ?? '—'],
      ['已发现群聊', snapshot ? sessions.length : '—'],
      ['就绪群聊', snapshot ? sessions.filter(([, target]) => target.eligible).length : '—']];
    const targetTitle = (session, target) => `群聊 · ${target.target_name || target.group_id || session}`;
    const busy = state.proactiveBusy || loadingProactive;
    const tabs = [
      ['preview', '预览与试发'],
      ['rules', '触发与防打扰'],
      ['feeds', '冲浪与过滤'],
      ['prompts', '提示词与灵感'],
    ];
    const tabBar = element('div', { className: 'subtabs', role: 'tablist', 'aria-label': '主动聊天分组' },
      tabs.map(([key, title]) => element('button', {
        type: 'button', className: 'subtab', role: 'tab',
        'aria-selected': String(state.proactiveTab === key),
        onclick: () => { state.proactiveTab = key; render(); },
      }, title)));

    let body;
    if (state.proactiveTab === 'rules') {
      body = element('div', { className: 'stack' },
        settingsCard('频率、时段与冷却', 'proactive', ['enabled', 'daily_max', 'min_interval_hours',
          'active_start_time', 'active_end_time', 'idle_min_minutes', 'idle_max_hours', 'max_consecutive_unanswered',
          'check_interval_minutes', 'trigger_probability'], '默认低频防打扰：活跃时段内冷场达到门槛才随机抽样冒泡。', { masterSwitch: 'enabled' }),
        settingsCard('目标范围与上下文', 'proactive', ['target_groups', 'use_recent_context', 'use_livingmemory'],
          '目标群留空时自动跟随群白名单；私聊主动陪伴请前往「私聊陪伴 → 作息与主动陪伴」管理。'));
    } else if (state.proactiveTab === 'feeds') {
      body = element('div', { className: 'stack' },
        settingsCard('实时榜单直抓（低配零消耗）与通用关键词过滤', 'proactive', ['use_live_feeds', 'feed_sources', 'custom_rss_urls',
          'feed_prefer_keywords', 'feed_exclude_keywords'], '偏好词与屏蔽词会同时作用于本地热榜直抓和下方的联网搜索模型。'),
        settingsCard('联网搜索升级（web_search / 可选 X）', 'proactive', ['scout_provider_id', 'scout_enable_web_search',
          'scout_include_x', 'scout_replace_live_feeds', 'scout_sources', 'scout_prompt'],
          '用支持 web_search 的模型（如 GPT / Gemini）联网搜 B站、贴吧、知乎、ACG 与 AI 媒体；可独立开关 X 检索或替代低配直抓。'));
    } else if (state.proactiveTab === 'prompts') {
      body = element('div', { className: 'stack' },
        settingsCard('主动群聊主提示词与灵感池', 'proactive', ['prompt', 'topics'], '默认权重：85% 实时冲浪搬屎 / 15% 虚拟世界个人日常碎片（不翻群聊旧账）。'),
        settingsCard('实时冲浪筛选与搬屎提示词', 'proactive', ['feed_prompt'], '附在 B站 / 贴吧 / 知乎 / RSS 素材上方，控制挑选口味与吐槽方式。'));
    } else {
      const controls = element('div', { className: 'actions' },
        button('生成预览（不发送）', () => void triggerProactive(true), 'primary small', busy || !state.proactiveSession),
        button('立即试发一条', () => void triggerProactive(false), 'small danger', busy || !state.proactiveSession));
      const selection = select(state.proactiveSession, sessions.length ? sessions.map(([session, target]) =>
        [session, `${targetTitle(session, target)} · ${label(target.eligible ? 'ok' : target.reason)}`]) : [['', '暂无已发现会话']],
      '试发目标会话', value => { state.proactiveSession = value; render(); });
      selection.disabled = busy || !sessions.length;
      const last = state.proactiveResult;
      const result = last?.result;
      const resultView = last ? proactiveResultView(result) :
        empty('选择会话后点「生成预览（不发送）」即可测试人格、素材过滤与生成文案。');
      const records = (snapshot?.records || []).filter(record => !record.is_private).slice().reverse().slice(0, 10);
      body = element('div', { className: 'stack' },
        settingsCard('快速总控', 'proactive', ['enabled', 'provider_id', 'scout_provider_id', 'persona_id',
          'active_start_time', 'active_end_time', 'daily_max'], '主聊天模型留空即用默认全局模型；联网搜索模型单独用于搜全网热点。', { masterSwitch: 'enabled' }),
        card('手动预览与试发', element('div', { className: 'stack' },
          state.errors.proactive && empty(state.errors.proactive),
          !snapshot && !state.errors.proactive && element('small', {}, '正在读取主动群聊状态…'),
          field('目标会话', selection), controls,
          element('small', {}, '使用已保存配置强制试跑；改完配置记得先保存并热生效。'),
          state.proactiveBusy ? element('p', { role: 'status' }, '正在生成…') : resultView),
        button('刷新状态', () => void refreshProactive(), 'small', busy)),
        card('已发现群聊状态', sessions.length ? table(['会话', '状态', '今日次数', '最近真人消息', '最近主动消息', '连续无人回应'],
          sessions.map(([session, target]) => row(
            element('span', { className: 'col-session', title: session }, shortId(target.target_name || target.group_id || session)),
            badge(label(target.eligible ? 'ok' : target.reason), target.eligible ? 'good' : 'warn'),
            target.daily_count ?? 0, element('span', { className: 'col-time' }, dateTime(target.last_human_ts)),
            element('span', { className: 'col-time' }, dateTime(target.last_proactive_ts)),
            target.consecutive_unanswered ?? 0))) : empty(snapshot ? '收到消息后，已发现群聊会显示在这里。' : '正在读取…')),
        card('最近主动群聊记录', records.length ? table(['时间', '会话', '话题', '内容', '结果', '错误'],
          records.map(record => row(
            element('span', { className: 'col-time' }, dateTime(record.timestamp)),
            element('span', { className: 'col-session', title: record.target_name || record.session }, shortId(record.target_name || record.session)),
            element('div', { className: 'col-topic', title: record.topic_hint || undefined }, shortTopic(record.topic_hint)),
            element('div', { className: 'col-content' }, record.content || '—'),
            element('span', { className: 'col-status' }, badge(label(record.status), record.status === 'failed' ? 'bad' : record.status === 'sent' ? 'good' : record.status === 'skipped' ? 'warn' : '')),
            element('span', { className: 'col-error' }, record.error || '—')))) : empty(snapshot ? '暂无主动群聊记录。' : '正在读取记录…'),
        null, '按时间倒序显示最近 10 条'));
    }

    return element('div', { className: 'stack' },
      element('div', { className: 'stats' }, stats.map(([title, value]) =>
        element('div', { className: 'card stat' }, element('small', {}, title), element('strong', {}, value)))),
      tabBar,
      body);
  }

  function promptMetrics(value) {
    const chars = Array.from(value);
    const ascii = chars.filter(char => char.charCodeAt(0) <= 127).length;
    return `${chars.length} 字符 · 约 ${chars.length - ascii + Math.ceil(ascii / 4)} Token`;
  }
  function promptEditor(key, title, description) {
    const id = `config-prompts-${key}`;
    const metrics = element('small', { role: 'status' }, promptMetrics(state.draft.prompts[key]));
    const change = value => { metrics.textContent = promptMetrics(value); setValue('prompts', key, value); };
    const editor = textInput(state.draft.prompts[key], title, change, { multiline: true, rows: 12 });
    editor.className = 'prompt-editor';
    editor.id = `${id}-input`;
    const wrapper = card(title, [editor, metrics], button('恢复默认', () => {
      editor.value = state.schema.prompts.items[key].default;
      change(editor.value);
    }, 'small'), description);
    wrapper.id = id;
    wrapper.classList.add('field', 'wide');
    return wrapper;
  }
  const promptTabs = [
    ['decision_prompt', '决策 Prompt（读空气 AI）', '仅在需要判断是否插话时发送；支持 {bias_hint} 占位符。'],
    ['reply_prompt', '群聊回复 Prompt', '群聊时附加在角色人设前，约束说话人区分、连发合并与称呼。'],
    ['private_reply_prompt', '私聊回复 Prompt', '私聊时附加在角色人设前，约束连发合并理解与称呼。'],
  ];
  function promptsPage() {
    const sample = state.sample;
    let loaded = false;
    const output = element('div', { className: 'stack', 'aria-live': 'polite' }, element('small', {}, '展开后将按当前草稿拼装预览。'));
    const schedule = livePreview('prompts/preview', () => ({ ...sample, history: lines(sample.history), config: patch() }), result => {
      return element('div', { className: 'stack' }, [
        ['decision', '决策 Prompt（发给读空气模型）'],
        ['reply_system', '群聊回复系统 Prompt（附加到人设前）'],
        ['reply_user', '群聊回复用户 Prompt（发给主回复模型）'],
        ['private_system', '私聊回复系统 Prompt（附加到人设前）'],
      ].map(([key, title]) => {
        const { prompt, chars, estimated_tokens: tokens } = result[key];
        return card(title, element('pre', { className: 'prompt-output', tabIndex: 0 }, prompt), null, `${chars} 字符 · 约 ${tokens} Token`);
      }));
    }, output);
    const text = (key, title, multiline = false) => field(title, textInput(sample[key], title, value => {
      sample[key] = value;
      if (drawer.open) schedule();
    }, { multiline }), null, multiline);
    const drawer = element('details', {
      className: 'card prompt-debug-drawer',
      ontoggle: () => {
        if (drawer.open) {
          loaded = true;
          schedule();
        }
      },
    },
    element('summary', {}, '调试：预览拼装后的完整 Prompt（仅用于测试，不影响实际配置）'),
    element('div', { className: 'stack drawer-body' },
      element('div', { className: 'field-grid' },
        text('history', '模拟近期群聊（每行一条）', true),
        text('latest', '模拟最新发言', true),
        text('emotion', '当前情绪'),
        text('note', '对象备注'),
        text('time_cue', '时间间隔提示'),
        text('quiet_cue', '深夜作息提示'),
        toggle(sample.closing, '疲劳收尾', value => { sample.closing = value; if (drawer.open) schedule(); })),
      output));
    updatePreview = () => { if (drawer.open && loaded) schedule(); };
    const active = promptTabs.find(([key]) => key === state.promptTab) || promptTabs[0];
    return element('div', { className: 'stack' },
      subtabBar('提示词切换', promptTabs.map(([key, title]) => [key, title]), active[0], key => { state.promptTab = key; }),
      promptEditor(active[0], active[1], active[2]),
      drawer);
  }

  let loadingVoice = false;
  function isVoiceUiInteractiveBusy() {
    if ([...content.querySelectorAll('audio')].some(el => !el.paused && !el.ended)) return true;
    const active = document.activeElement;
    return Boolean(active && content.contains(active) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName));
  }
  async function refreshVoice({ background = false } = {}) {
    if (loadingVoice || state.voiceBusy) return;
    if (background && state.voiceTab === 'settings') return;
    loadingVoice = true;
    if (!background) render();
    try {
      state.voiceStatus = await api('voice/status');
      delete state.errors.voice;
    } catch (error) {
      state.errors.voice = `无法读取语音模式状态：${error.message}`;
    } finally {
      loadingVoice = false;
      if (state.page === 'voice' && !(background && isVoiceUiInteractiveBusy())) render();
    }
  }
  async function runVoiceWindow(action, sessionKey = state.voiceTargetSession, minutes = state.voiceManualMinutes) {
    if (state.voiceBusy) return;
    state.voiceBusy = true;
    render();
    try {
      const payload = action === 'activate'
        ? { action, session_key: sessionKey || 'global', minutes: Number(minutes) || 15 }
        : { action, session_key: sessionKey || 'global' };
      const response = await api('voice/window', payload);
      state.voiceStatus = response.status;
      delete state.errors.voice;
      notice(action === 'activate' ? `已为「${sessionKey || 'global'}」开启 ${payload.minutes} 分钟语音窗口` : `已结束「${sessionKey || 'global'}」语音窗口`, 'ok');
    } catch (error) {
      notice(error.message, 'error');
    } finally {
      state.voiceBusy = false;
      if (state.page === 'voice') render();
    }
  }
  async function toggleVoiceEnabled(nextValue) {
    if (state.voiceToggleBusy) return;
    state.voiceToggleBusy = true;
    render();
    try {
      const result = await api('config', { voice: { enabled: Boolean(nextValue) } });
      if (state.config?.voice) state.config.voice.enabled = Boolean(result.config?.voice?.enabled ?? nextValue);
      if (state.draft?.voice) state.draft.voice.enabled = Boolean(result.config?.voice?.enabled ?? nextValue);
      updateSaveStatus();
      notice(nextValue ? '已开启语音模式并热生效' : '已关闭语音模式并热生效', 'ok');
      void refreshVoice({ background: true });
    } catch (error) {
      notice(`切换语音模式失败：${error.message}`, 'error');
    } finally {
      state.voiceToggleBusy = false;
      if (state.page === 'voice') render();
    }
  }
  async function toggleVoiceAlways(nextAlways) {
    if (state.voiceToggleBusy) return;
    state.voiceToggleBusy = true;
    render();
    try {
      const nextMode = nextAlways ? 'always' : 'random_window';
      const voicePatch = nextAlways ? { enabled: true, mode: nextMode } : { mode: nextMode };
      const result = await api('config', { voice: voicePatch });
      const saved = result.config?.voice;
      if (state.config?.voice) {
        if (nextAlways) state.config.voice.enabled = Boolean(saved?.enabled ?? true);
        state.config.voice.mode = saved?.mode ?? nextMode;
      }
      if (state.draft?.voice) {
        if (nextAlways) state.draft.voice.enabled = Boolean(saved?.enabled ?? true);
        state.draft.voice.mode = saved?.mode ?? nextMode;
      }
      updateSaveStatus();
      notice(nextAlways ? '已开启常驻语音模式（最高优先级，突破每日上限）' : '已退出常驻语音，恢复随机时间窗口模式', 'ok');
      void refreshVoice({ background: true });
    } catch (error) {
      notice(`切换常驻语音失败：${error.message}`, 'error');
    } finally {
      state.voiceToggleBusy = false;
      if (state.page === 'voice') render();
    }
  }
  async function testVoiceTts() {
    const text = (state.voiceTestText || '').trim();
    if (!text) return notice('请先输入测试台词', 'error');
    if (state.voiceTestBusy) return;
    state.voiceTestBusy = true;
    render();
    try {
      const result = await api('voice/test', { text });
      state.voiceTestResult = result;
      if (!result.ok) notice(`试音失败：${result.error || '未知错误'}`, 'error');
    } catch (error) {
      state.voiceTestResult = { ok: false, error: error.message };
      notice(`试音失败：${error.message}`, 'error');
    } finally {
      state.voiceTestBusy = false;
      if (state.page === 'voice') render();
    }
  }
  async function playVoiceRecord(rec) {
    if (!rec?.audio_file || state.voiceReplayBusy) return;
    state.voiceReplayBusy = rec.audio_file;
    render();
    try {
      const res = await api(`voice/audio?file=${encodeURIComponent(rec.audio_file)}`);
      state.voiceReplay = { ...res, text_preview: rec.text_preview || '', target_name: rec.target_name || '' };
    } catch (error) {
      notice(`回放失败：${error.message}`, 'error');
    } finally {
      state.voiceReplayBusy = '';
      if (state.page === 'voice') render();
    }
  }
  const voiceFields = {
    strategy: ['enabled', 'mode', 'scope', 'window_scope', 'window_trigger_probability',
      'window_duration_min_minutes', 'window_duration_max_minutes', 'cooldown_min_minutes', 'cooldown_max_minutes',
      'in_window_probability', 'per_reply_probability', 'reply_to_voice_boost',
      'allow_model_trigger', 'model_trigger_cooldown_minutes', 'daily_limit'],
    guardrails: ['min_chars', 'max_chars', 'skip_structured_list',
      'strip_stage_directions', 'also_send_text', 'exclude_platforms'],
    advanced: ['api_base_url', 'api_key', 'model', 'voice', 'response_format', 'speed', 'timeout_sec'],
  };
  function formatCountdown(seconds) {
    if (!seconds || seconds <= 0) return '—';
    const total = Math.ceil(seconds);
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return mins > 0 ? `${mins} 分 ${secs} 秒` : `${secs} 秒`;
  }
  function voicePage() {
    const snapshot = state.voiceStatus;
    const health = snapshot?.health;
    const windows = snapshot?.windows || [];
    const activeWindows = windows.filter(item => item.phase === 'active');
    const visibleWindows = windows.filter(item => item.phase === 'active' || item.phase === 'cooldown');
    const dailyLimit = snapshot?.daily_limit ?? state.config?.voice?.daily_limit ?? 20;
    const dailyText = snapshot ? (dailyLimit > 0 ? `${snapshot.daily_count} / ${dailyLimit}` : `${snapshot.daily_count}（不限）`) : '—';
    const currentMode = state.config?.voice?.mode || 'random_window';
    const stats = [
      ['TTS 服务状态', !health ? '未检测' : health.online ? '在线' : '离线'],
      ['当前触发模式', label(currentMode)],
      ['活跃语音窗口', snapshot ? activeWindows.length : '—'],
      ['今日语音条数', dailyText],
    ];
    const busy = state.voiceBusy || loadingVoice;
    const voiceEnabled = Boolean(state.config?.voice?.enabled);
    const voiceAlways = voiceEnabled && state.config?.voice?.mode === 'always';
    const refreshBtn = button('检测连通性', () => void refreshVoice(), 'small', busy);

    const masterToggle = toggle(
      voiceEnabled,
      voiceEnabled ? '语音模式总开关 · 已开启' : '语音模式总开关 · 已关闭',
      value => void toggleVoiceEnabled(value),
    );
    const masterCheckbox = masterToggle.querySelector('input');
    if (masterCheckbox) masterCheckbox.disabled = state.voiceToggleBusy;

    const alwaysToggle = toggle(
      voiceAlways,
      voiceAlways ? '一直维持语音（最高优先级 · 突破每日上限）' : '一直维持语音模式（常驻）',
      value => void toggleVoiceAlways(value),
    );
    const alwaysCheckbox = alwaysToggle.querySelector('input');
    if (alwaysCheckbox) alwaysCheckbox.disabled = state.voiceToggleBusy;

    const topControlCard = card('语音模式总控与 TTS 连通性', element('div', { className: 'stack' },
      element('div', { className: 'voice-hero', 'data-on': String(voiceEnabled) },
        element('div', { className: 'voice-hero-main' },
          element('span', { className: 'voice-dot', 'data-state': !health ? '' : health.online ? 'online' : 'offline' }),
          masterToggle,
          alwaysToggle),
        element('div', { className: 'actions' }, refreshBtn)),
      element('div', { className: 'actions' },
        badge(!health ? 'TTS 未检测' : health.online ? 'TTS 服务在线' : 'TTS 服务离线', !health ? '' : health.online ? 'good' : 'bad'),
        health?.configured_model && badge(`模型：${health.configured_model}`),
        typeof health?.latency_ms === 'number' && badge(`延迟 ${health.latency_ms} ms`)),
      health?.url && element('small', {}, `检测地址：${health.url}${health.error ? ` · ${health.error}` : ''}`)));

    const testInput = element('input', {
      type: 'text', value: state.voiceTestText, placeholder: '输入一句测试台词，调用已配置的 OpenAI 兼容 TTS 服务试听',
      oninput: event => { state.voiceTestText = event.target.value; },
    });
    const testResult = state.voiceTestResult;
    let testPreview = null;
    if (state.voiceTestBusy) {
      testPreview = element('p', { role: 'status' }, '正在合成语音…');
    } else if (testResult?.ok && testResult.audio_base64) {
      const audio = element('audio', {
        className: 'voice-audio', controls: true, preload: 'auto',
        src: `data:${testResult.mime_type || 'audio/mpeg'};base64,${testResult.audio_base64}`,
      });
      testPreview = element('div', { className: 'stack' },
        element('small', {}, `合成成功 · 耗时 ${testResult.elapsed_ms ?? '—'} ms · 大小 ${Math.round((testResult.size_bytes || 0) / 1024)} KB`),
        audio);
    } else if (testResult && !testResult.ok) {
      testPreview = element('small', { className: 'bad' }, `试音失败：${testResult.error || '请确认 TTS API 地址与参数已正确配置'}`);
    }
    const serviceCard = card('在线试音测试', element('div', { className: 'stack' },
      field('在线试音台词', testInput, '使用已保存的 TTS 参数调用 OpenAI 兼容接口（本机回环地址自动绕过系统代理）。'),
      element('div', { className: 'actions' },
        button('生成并试听', () => void testVoiceTts(), 'primary small', state.voiceTestBusy)),
      testPreview));

    const sessionOptions = [['global', '全局共享窗口 (global)']];
    const sessionLabelMap = new Map([['global', '全局共享窗口 (global)']]);
    for (const item of snapshot?.sessions || []) {
      const displayLabel = item.label || item.session_key;
      sessionOptions.push([item.session_key, displayLabel]);
      sessionLabelMap.set(item.session_key, displayLabel);
    }
    if (!sessionOptions.some(([key]) => key === state.voiceTargetSession)) {
      state.voiceTargetSession = sessionOptions[0][0];
    }
    const targetSelect = select(state.voiceTargetSession, sessionOptions, '目标会话', value => {
      state.voiceTargetSession = value;
      render();
    });
    const activateBtn = button(`立即开启 ${state.voiceManualMinutes} 分钟语音`, () => void runVoiceWindow('activate'), 'primary small', busy);
    const minutesInput = element('input', {
      type: 'number', min: '1', max: '480', step: '1', value: String(state.voiceManualMinutes),
      oninput: event => {
        state.voiceManualMinutes = Math.max(1, Math.min(480, Number(event.target.value) || 15));
        activateBtn.textContent = `立即开启 ${state.voiceManualMinutes} 分钟语音`;
      },
    });
    const windowControls = element('div', { className: 'stack' },
      !voiceEnabled && element('small', {}, '提示：当前「启用语音模式」总开关尚未开启，开启并保存后，手动或随机语音窗口才会生效。'),
      element('div', { className: 'field-grid' },
        field('目标会话 / 全局', targetSelect),
        field('手动开启时长（分钟）', minutesInput)),
      element('div', { className: 'actions' },
        activateBtn,
        button('提前结束选中窗口', () => void runVoiceWindow('deactivate'), 'small danger', busy)),
      visibleWindows.length ? table(['会话', '状态', '方式', '剩余倒计时', '窗口内语音', '操作'], visibleWindows.map(item =>
        row(
          element('span', { title: item.session_key }, sessionLabelMap.get(item.session_key) || shortId(item.session_key)),
          badge(label(item.phase), item.phase === 'active' ? 'good' : 'warn'),
          item.manual ? '手动开启' : '自动随机',
          item.phase === 'active' ? formatCountdown(item.remaining_seconds) : `冷却剩 ${formatCountdown(item.cooldown_remaining_seconds)}`,
          String(item.window_replies ?? 0),
          item.phase === 'active'
            ? button('提前结束', () => void runVoiceWindow('deactivate', item.session_key), 'small danger', busy)
            : button('立即开启', () => void runVoiceWindow('activate', item.session_key, state.voiceManualMinutes), 'small', busy),
        ))) : empty('当前没有活跃或冷却中的语音窗口。'));
    const windowCard = card('活跃语音窗口监控与手动控制', windowControls, refreshBtn);

    const probabilities = snapshot?.probabilities || [];
    const voiceProbCard = card('实时语音触发概率（按会话）', probabilities.length
      ? element('div', { className: 'group-grid' }, probabilities.map(item => {
        const mtStatus = !item.allow_model_trigger ? '已关闭'
          : item.model_trigger_ready ? '可用'
            : item.model_trigger_cooldown_remaining_seconds > 0
              ? `冷却剩 ${formatCountdown(item.model_trigger_cooldown_remaining_seconds)}`
              : '暂不可用';
        const rows = [
          ['最终语音概率', percent(item.probability)],
          ['当前阶段', label(item.phase)],
          ['生效模式', label(item.mode)],
          ['判定说明', label(item.reason)],
          ['模型自主 [VOICE]', mtStatus],
          ['对方发语音倍率', `×${number(item.reply_to_voice_boost ?? 2)}`],
          ['今日剩余额度', item.daily_limit > 0 ? `${item.daily_remaining} / ${item.daily_limit}` : '不限'],
        ];
        if (item.priority_override) rows.push(['优先级', '最高（突破每日上限）']);
        if (item.override_by_global) rows.push(['全局手动开窗', '生效中（覆盖单会话）']);
        if (item.remaining_seconds > 0) rows.push(['窗口剩余', formatCountdown(item.remaining_seconds)]);
        if (item.cooldown_remaining_seconds > 0) rows.push(['冷却剩余', formatCountdown(item.cooldown_remaining_seconds)]);
        if (item.blocked) rows.push(['拦截原因', label(item.blocked)]);
        const tone = item.phase === 'active' ? 'good' : item.phase === 'blocked' ? 'bad' : 'warn';
        return element('article', { className: 'card' },
          element('div', { className: 'group-head' },
            element('div', {},
              element('h3', { title: item.session_key }, item.label || shortId(item.session_key)),
              element('small', {}, `${item.platform || '未知平台'} · ${label(item.reason)}`)),
            element('div', {},
              element('span', { className: 'group-probability' }, percent(item.probability)), ' ',
              badge(label(item.phase), tone))),
          element('details', {
            open: state.openVoiceProb.has(item.session_key),
            ontoggle: event => {
              if (event.target.open) state.openVoiceProb.add(item.session_key);
              else state.openVoiceProb.delete(item.session_key);
            },
          },
          element('summary', {}, '当前概率拆解'),
          definitionList(rows, 'breakdown')));
      }))
      : empty(snapshot ? '暂无已发现会话，产生群聊或私聊互动后会实时显示各会话的语音概率。' : '尚未读取实时语音概率。'), refreshBtn);

    const voiceRecords = (snapshot?.records || []).slice(0, 30);
    const replayBox = state.voiceReplay?.audio_base64 ? element('div', { className: 'stack' },
      element('small', {}, `正在回放：${state.voiceReplay.target_name || '语音记录'} · ${state.voiceReplay.text_preview || state.voiceReplay.file}`),
      element('audio', {
        className: 'voice-audio', controls: true, autoplay: true, preload: 'auto',
        src: `data:${state.voiceReplay.mime_type || 'audio/mpeg'};base64,${state.voiceReplay.audio_base64}`,
      })) : null;
    const recordsCard = card('最近语音发送记录', element('div', { className: 'stack' },
      replayBox,
      voiceRecords.length
        ? table(['时间', '试听', '对象', '触发方式', '内容摘要', '结果'], voiceRecords.map(rec => {
          const rawTarget = sessionLabelMap.get(rec.session_key) || rec.target_name || rec.session_key;
          const shortTarget = rawTarget.replace(/([A-Fa-f0-9]{10})[A-Fa-f0-9]{12,}([A-Fa-f0-9]{4})/g, '$1…$2');
          const metaParts = [];
          if (rec.elapsed_ms > 0) metaParts.push(`${rec.elapsed_ms}ms`);
          if (rec.size_bytes > 0) metaParts.push(`${Math.round(rec.size_bytes / 1024)}KB`);
          if (rec.error) metaParts.push(rec.error);
          const tone = rec.status === 'sent' ? 'good' : rec.status === 'fallback' ? 'warn' : 'bad';
          const replayCell = rec.audio_available
            ? button(state.voiceReplayBusy === rec.audio_file ? '加载中' : '▶ 试听', () => void playVoiceRecord(rec), 'small primary', Boolean(state.voiceReplayBusy))
            : element('small', { title: '升级前的旧记录或音频已清理' }, '无音频');
          return row(
            element('span', { className: 'col-time' }, dateTime(rec.timestamp)),
            replayCell,
            element('span', { className: 'col-session', title: `${rawTarget} (${rec.session_key})` }, shortTarget),
            element('div', {},
              badge(label(rec.source)),
              element('div', {}, element('small', {}, label(rec.reason)))),
            element('div', { className: 'col-content' }, rec.text_preview || '—'),
            element('div', {},
              badge(label(rec.status), tone),
              metaParts.length ? element('div', {}, element('small', {}, metaParts.join(' · '))) : null),
          );
        }))
        : empty(snapshot ? '暂无语音发送记录。' : '尚未读取语音发送记录。')), refreshBtn, '按时间倒序保留最近 30 条（新发语音保留音频，点「▶ 试听」可随时回放）');

    const voiceTabs = [
      ['control', '实时概率与控制'],
      ['records', `发送记录 (${voiceRecords.length})`],
      ['settings', '策略与连接设置'],
    ];
    const tabBar = element('div', { className: 'subtabs', role: 'tablist', 'aria-label': '语音模式分组' },
      voiceTabs.map(([key, title]) => element('button', {
        type: 'button', className: 'subtab', role: 'tab',
        'aria-selected': String(state.voiceTab === key),
        onclick: () => { state.voiceTab = key; render(); },
      }, title)));

    let tabBody;
    if (state.voiceTab === 'records') {
      tabBody = recordsCard;
    } else if (state.voiceTab === 'settings') {
      tabBody = element('div', { className: 'stack' },
        settingsCard('OpenAI 兼容 TTS 连接设置', 'voice', voiceFields.advanced,
          '填写任意 OpenAI 兼容 /audio/speech 接口地址、API Key、模型与音色；本机回环地址自动绕过系统代理。'),
        settingsCard('语音模式与随机窗口策略', 'voice', voiceFields.strategy,
          '控制语音总开关、常驻/随机时间窗口/单条概率、对方发语音呼应倍率、模型 [VOICE] 主动触发与每日上限。', { masterSwitch: 'enabled' }),
        settingsCard('文本护栏与平台过滤', 'voice', voiceFields.guardrails,
          '控制字数上下限、结构化列表跳过、括号动作清理与排除平台；合成失败或超时自动静默降级回原文字流程。'));
    } else {
      tabBody = element('div', { className: 'stack' },
        voiceProbCard,
        windowCard,
        serviceCard);
    }

    return element('div', { className: 'stack' },
      topControlCard,
      element('div', { className: 'stats' }, stats.map(([title, value]) =>
        element('div', { className: 'card stat' }, element('small', {}, title), element('strong', {}, value)))),
      tabBar,
      state.errors.voice && empty(state.errors.voice, button('重试', () => void refreshVoice(), 'small', busy)),
      tabBody);
  }

  const views = { overview, aliases: aliasesPage, rhythm: rhythmPage, filters: filtersPage, private: privatePage,
    voice: voicePage, style: stylePage, proactive: proactivePage, prompts: promptsPage };
  function isWidePage() {
    if (state.page === 'overview' || state.page === 'aliases' || state.page === 'voice') return true;
    if (state.page === 'proactive' && state.proactiveTab === 'preview') return true;
    if (state.page === 'private' && (state.privateTab === 'sessions' || state.privateTab === 'companion')) return true;
    return false;
  }
  function render() {
    updatePreview = null;
    content.dataset.wide = String(isWidePage());
    const [title, , description] = pages[state.page];
    const needsConfig = state.page !== 'overview' && state.page !== 'aliases';
    let body;
    if (needsConfig && !state.draft) {
      body = empty(state.errors.config || '正在读取配置…',
        state.errors.config && button('重试', () => void loadConfig(), 'small'));
    } else {
      try {
        body = views[state.page]();
      } catch (error) {
        body = empty(`页面渲染失败：${error.message}。若刚更新过插件，请先在 AstrBot 中重启或重载插件。`,
          button('重新加载配置', () => void loadConfig(), 'small'));
      }
    }
    content.replaceChildren(element('header', { className: 'page-head' }, element('h1', {}, title), element('p', {}, description)), body);
    for (const tab of $('navigation').children) {
      if (tab.dataset.page === state.page) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    }
  }
  function showPage(page, target) {
    state.page = page;
    render();
    if (page === 'proactive') void refreshProactive();
    if (page === 'private') void refreshPrivate({ background: Boolean(target) });
    if (page === 'voice') void refreshVoice({ background: Boolean(target) });
    if (target) {
      const targetNode = $(target);
      if (targetNode) {
        const collapsedCard = targetNode.closest('.card.is-collapsed');
        if (collapsedCard) collapsedCard.classList.remove('is-collapsed');
        const wordDrawer = targetNode.querySelector('details.word-drawer') || targetNode.closest('details.word-drawer');
        if (wordDrawer) {
          wordDrawer.open = true;
          state.openDrawers.add(target);
        }
        targetNode.classList.add('highlight');
        targetNode.scrollIntoView({ block: 'center' });
        targetNode.querySelector('input:not([type="range"]), textarea, select, button')?.focus({ preventScroll: true });
        setTimeout(() => targetNode.classList.remove('highlight'), 1800);
      }
    } else {
      window.scrollTo(0, 0);
      if (page === 'overview') void refreshOverview();
      if (page === 'aliases' && !state.aliasBusy) void refreshAliases();
    }
  }

  const search = $('search');
  const results = $('search-results');
  function closeSearch() {
    results.hidden = true;
    search.setAttribute('aria-expanded', 'false');
  }
  function showSearch() {
    const query = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!query.length) return closeSearch();
    const matched = Object.entries(state.schema || {}).flatMap(([group, section]) => Object.entries(section.items)
      .filter(([key, spec]) => query.every(word => `${section.description} ${spec.description} ${group} ${key}`.toLowerCase().includes(word)))
      .map(([key, spec]) => ({ group, key, title: spec.description })));
    results.replaceChildren(...matched.map(({ group, key, title }) => element('button', { type: 'button', className: 'search-result',
      onclick: () => {
        search.value = '';
        closeSearch();
        const legacyPrivateTarget = group === 'proactive' &&
          ({ allow_private: 'proactive_enabled', target_private_users: 'proactive_users' })[key];
        if (legacyPrivateTarget) {
          state.privateTab = 'companion';
          showPage('private', `config-private_chat-${legacyPrivateTarget}`);
          return;
        }
        if (group === 'rhythm') {
          const found = Object.entries(rhythmTabMap).find(([, keys]) => keys.includes(key));
          if (found) state.rhythmTab = found[0];
        }
        if (group === 'style' || group === 'segment') {
          const found = Object.entries(styleTabMap).find(([, keys]) => keys.includes(key));
          if (found) state.styleTab = found[0];
        }
        if (group === 'prompts') {
          if (promptTabs.some(([tabKey]) => tabKey === key)) state.promptTab = key;
        }
        if (group === 'proactive') {
          const found = Object.entries(proactiveTabMap).find(([, keys]) => keys.includes(key));
          if (found) state.proactiveTab = found[0];
        }
        if (group === 'private_chat') {
          const found = Object.entries(privateTabMap).find(([, keys]) => keys.includes(key));
          if (found) state.privateTab = found[0];
        }
        if (group === 'voice') {
          state.voiceTab = 'settings';
        }
        const targetKey = group === 'private_chat' && key === 'ignore_emoji' ? 'emoji_policy' : key;
        showPage(configPage[group], `config-${group}-${targetKey}`);
      } },
    element('strong', {}, title), element('small', {}, `${pages[configPage[group]][0]} · ${group}.${key}`))));
    if (!matched.length) results.append(empty(state.schema ? '没有匹配的配置' : '配置尚未加载'));
    results.hidden = false;
    search.setAttribute('aria-expanded', 'true');
  }
  search.addEventListener('input', showSearch);
  search.addEventListener('focus', showSearch);
  $('search').parentElement.addEventListener('keydown', event => {
    const matches = [...results.querySelectorAll('button')];
    const index = matches.indexOf(document.activeElement);
    if (event.key === 'Escape') { search.focus(); closeSearch(); }
    else if (!results.hidden && matches.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      const next = index < 0 && event.key === 'ArrowUp' ? matches.length - 1 :
        (index + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length;
      matches[next].focus();
    } else if (event.key === 'Enter' && document.activeElement === search && !results.hidden && matches.length) {
      event.preventDefault();
      matches[0].click();
    }
  });
  document.addEventListener('click', event => { if (!search.parentElement.contains(event.target)) closeSearch(); });
  document.addEventListener('focusin', event => { if (!search.parentElement.contains(event.target)) closeSearch(); });

  async function loadConfig() {
    try {
      const result = await api('config');
      state.schema = result.schema;
      useConfig(result.config);
      delete state.errors.config;
      setConnection('ok');
      if (document.activeElement === search) showSearch();
    } catch (error) {
      state.errors.config = `无法读取配置：${error.message}`;
      if (!state.status) setConnection('error');
    } finally {
      if (state.page !== 'aliases') render();
    }
  }
  let refreshing = false;
  async function refreshOverview() {
    if (refreshing || state.groupBusy.size) return;
    refreshing = true;
    try {
      const [status, traces] = await Promise.allSettled([api('status'), api('traces')]);
      const hadStatus = Boolean(state.status);
      if (status.status === 'fulfilled') {
        if (!state.groupBusy.size) state.status = status.value;
        delete state.errors.status;
        setConnection('ok');
      } else {
        state.errors.status = `无法读取群状态：${status.reason.message}`;
        setConnection('error');
      }
      if (traces.status === 'fulfilled') {
        state.traces = traces.value.traces;
        delete state.errors.traces;
      } else state.errors.traces = `无法读取决策追踪：${traces.reason.message}`;
      const waitingForStatus = !hadStatus && state.status && ['rhythm', 'filters', 'proactive'].includes(state.page);
      if ((state.page === 'overview' && !state.groupBusy.size) || waitingForStatus) render();
    } finally {
      refreshing = false;
    }
  }
  let loadingAliases = false;
  async function refreshAliases() {
    if (loadingAliases || state.aliasBusy) return;
    loadingAliases = true;
    try {
      const result = await api('aliases');
      if (!state.aliasBusy) state.aliases = result;
      delete state.errors.aliases;
    } catch (error) {
      state.errors.aliases = `无法读取别名：${error.message}`;
      if (state.aliases && state.page === 'aliases') notice(state.errors.aliases, 'error');
    } finally {
      loadingAliases = false;
      if (state.page === 'aliases' && !state.aliasBusy) render();
    }
  }

  for (const [key, [title, icon]] of Object.entries(pages)) {
    const tab = element('button', { type: 'button', className: 'nav-button', onclick: () => showPage(key) },
      element('span', { className: 'nav-icon', 'aria-hidden': 'true' }, icon), title);
    tab.dataset.page = key;
    $('navigation').append(tab);
  }
  $('save').addEventListener('click', () => void persistConfig());
  $('save-float')?.addEventListener('click', () => void persistConfig());
  $('discard')?.addEventListener('click', () => discardConfig());
  render();
  void Promise.all([loadConfig(), refreshOverview()]).finally(() => content.setAttribute('aria-busy', 'false'));
  setInterval(() => {
    if (state.page === 'overview' && !document.hidden) void refreshOverview();
    if (state.page === 'private' && !document.hidden) void refreshPrivate({ background: true });
    if (state.page === 'voice' && !document.hidden) void refreshVoice({ background: true });
  }, 8000);
})();
