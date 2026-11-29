const categories = {
  diagnostic: 'Диагностика', network: 'Сеть и VPN', sites: 'Сайты', services: 'Системные службы',
  docker: 'Контейнеры Docker', backup: 'Резервное копирование', updates: 'Обновления',
  logs: 'Системный журнал', router: 'Netcraze',
};

const states = {
  queued: 'В очереди', running: 'Выполняется', succeeded: 'Результат получен', failed: 'Ошибка',
  interrupted: 'Выполнение прервано',
  'awaiting-confirmation': 'Подтвердите на телефоне',
  'awaiting-approval': 'Ожидает подтверждения владельца', expired: 'Срок запроса истёк', issued: 'Команда принята',
};

const errorLabels = {
  'worker-restarted': 'Исполнитель перезапустился', 'worker-unavailable': 'Исполнитель недоступен',
  'observation-unavailable': 'Нет записи наблюдения', 'operation-failed': 'Ошибка при чтении данных',
  'result-too-large': 'Ответ превышает допустимый объём',
  'authorization-expired': 'Допуск отозван или истёк', 'reboot-unverified': 'Загрузка после команды не подтверждена',
  'owner-execution-failed': 'Исполнение или его результат не подтверждены',
  'permit-already-consumed': 'Допуск уже использован',
  'target-refused': 'Целевой узел отклонил допуск',
  'target-operation-unverified': 'Результат не подтверждён на узле',
  'target-busy': 'На целевом узле уже выполняется операция',
  'backup-busy': 'Штатное или ручное резервное копирование уже выполняется',
  'outcome-unknown': 'Результат неизвестен. Сверьте состояние узла перед новой заявкой',
};

const labels = {
  observed: 'Время наблюдения', status: 'Статус', http: 'HTTP', latency: 'Время ответа',
  cpu: 'CPU', memory: 'Всего RAM', available: 'Доступно RAM', uptime: 'Аптайм',
  collectionSeconds: 'Длительность опроса', snapshot: 'Последний снимок', readable: 'Репозиторий',
  snapshotId: 'Идентификатор снимка', destination: 'Цель проверки',
  interface: 'Интерфейс маршрута', routeType: 'Тип маршрута', tls: 'Проверка TLS', tcp: 'Проверка TCP',
  load1: 'Нагрузка за минуту', total: 'Обновления по индексам', metadataAt: 'Дата индексов APT',
};

const number = value => value.toLocaleString('ru-RU', { maximumFractionDigits: 2 });
const date = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleString('ru-RU') : '—';
const busy = state => state === 'queued' || state === 'running';
const traffic = bytes => Number.isFinite(bytes) ? `${number(bytes / 2**20)} МиБ` : '—';

export function nativeIccTransport(bridge) {
  if (!bridge?.iccRequest) return null;
  const calls = new Map();
  let sequence = 0;
  window.onIccOperatorReply = (id, status, text) => calls.get(id)?.(status, text);
  function send(item) {
    return new Promise((resolve, reject) => {
      const callback = ++sequence;
      const complete = (status, text) => {
        calls.delete(callback);
        clearTimeout(timer);
        if (status !== 200) { reject(Object.assign(new Error('ICC request failed'), { status })); return; }
        try { resolve(JSON.parse(text)); } catch (error) { reject(error); }
      };
      const timer = setTimeout(() => complete(503, ''), 18_000);
      calls.set(callback, complete);
      try {
        const call = item?.confirm ? bridge.iccConfirm : bridge.iccRequest;
        if (!call?.(callback, item?.id || '', item?.target || '', item?.code || '')) complete(503, '');
      } catch (_) { complete(503, ''); }
    });
  }
  return { list: () => send(null), request: send, canConfirm: !!bridge.iccConfirm,
    enroll: () => bridge.iccEnrollment(), unlock: () => bridge.iccUnlock() };
}

export function createIccControl({ el, element, group, row, empty, makeButton, targets, transport }) {
  const view = element('div', 'icc-stack', el('h1', '', 'Управление'));
  const workspace = el('div', 'icc-stack');
  view.append(workspace);
  const status = el('p', 'icc-empty');
  status.setAttribute('role', 'status');
  let selected = '';
  let operations = [];
  let entries = [];
  let loaded = false;
  let message = '';
  let accessCode = 0;
  let enrollment = '';
  let pending = null;
  let timer = 0;
  let revision = 0;
  let refreshing = false;
  let submitting = false;
  let credentialPending = false;
  let refreshAfterCredential = false;
  let criticalReview = null;

  function resultView(record) {
    const result = record.result;
    if (!result) return null;
    const values = Object.entries(labels).filter(([key]) => Object.hasOwn(result, key)).map(([key, label]) => {
      const value = result[key];
      if (value == null) return row(label, '—');
      switch (key) {
        case 'snapshot': case 'observed': case 'metadataAt': return row(label, date(value));
        case 'cpu': return row(label, `${number(value)} %`);
        case 'latency': case 'collectionSeconds': return row(label, `${number(value * 1000)} мс`);
        case 'memory': case 'available': return row(label, `${number(value / 2**30)} ГиБ`);
        case 'uptime': return row(label, `${number(value / 3600)} ч`);
        case 'readable': return row(label, value === 1 ? 'Снимок найден' : 'Нет подтверждения');
        case 'tcp': case 'tls': return row(label, value ? 'Пройдена' : 'Нет подтверждения');
        default: return row(label, String(value));
      }
    });
    const services = (result.services || []).map(service => row(service.name,
      service.up === 1 ? 'Активна' : service.up === 0 ? 'Остановлена' : 'Нет данных'));
    const interfaces = (result.interfaces || []).map(link => row(link.name,
      `↓ ${traffic(link.rx)} · ↑ ${traffic(link.tx)} · дропы ${link.drops ?? '—'}`));
    const tunnels = (result.tunnels || []).map(tunnel => row(tunnel.name,
      `↓ ${traffic(tunnel.rx)} · ↑ ${traffic(tunnel.tx)}`));
    const events = (result.events || []).map(event => row(event.unit, `${date(event.time)} · приоритет ${event.priority}`));
    const packages = (result.packages || []).map(item => row(item.name, item.version));
    return element('div', '', result.fresh === false ? empty('Наблюдение отсутствует или устарело') : null,
      ...values, ...services, ...interfaces, ...tunnels, ...events, ...packages);
  }

  function render() {
    status.textContent = message;
    status.hidden = !message;
    if (!transport) {
      workspace.replaceChildren(group('Доступ к управлению', empty('На этом подключении раздел пока недоступен.')));
      return;
    }
    const registry = targets();
    const byId = new Map(registry.map(target => [target.id, target]));
    if (!byId.has(selected)) selected = registry.find(target => target.active !== false)?.id || '';
    const chooser = el('select', 'icc-select');
    chooser.setAttribute('aria-label', 'Целевой узел');
    for (const target of registry) {
      const option = el('option', '', target.name);
      option.value = target.id;
      chooser.append(option);
    }
    chooser.value = selected;
    chooser.onchange = () => { selected = chooser.value; render(); };
    const actions = operations.filter(op => op.target === selected && ['read', 'change', 'critical'].includes(op.risk)
      && (!op.confirmation || transport.canConfirm));
    const actionRows = actions.map(op => {
      const run = makeButton(op.risk === 'read' ? 'Выполнить' : 'Запросить', () => submit({ target: op.target, code: op.code,
        id: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''),
      }), 'icc-control-run');
      run.disabled = refreshing || !!pending || entries.some(item => item.target === selected
        && (busy(item.state) || op.confirmation && ['awaiting-confirmation', 'awaiting-approval'].includes(item.state)));
      run.setAttribute('aria-label', op.name);
      return element('div', 'icc-control-action', element('div', '', el('strong', '', op.name),
        el('small', '', [categories[op.category] || op.category, op.risk === 'critical' ? 'Критическое действие' :
          op.risk === 'change' ? 'Требует подтверждения владельца' : ''].filter(Boolean).join(' · '))), run);
    });
    const openEntries = new Set(Array.from(workspace.querySelectorAll('details[open]'), details => details.dataset.operation));
    const history = entries.map(record => {
      const details = el('details', 'icc-control-record');
      details.dataset.operation = record.id;
      details.open = openEntries.has(record.id) || record.state === 'awaiting-confirmation';
      details.append(element('summary', '', element('span', '', el('strong', '', record.name),
        el('small', '', `${byId.get(record.target)?.name || record.target} · ${date(record.created)}`)),
        el('span', '', states[record.state] || record.state)),
      row('Продолжительность', Number.isFinite(record.duration) ? `${number(record.duration)} с` : '—'));
      if (record.state === 'awaiting-approval') details.append(row('Номер заявки', record.id));
      const scope = record.state === 'awaiting-confirmation' && actions.find(op => op.confirmation
        && op.target === record.target && op.code === record.code);
      if (scope) {
        details.append(row('Целевой узел', byId.get(record.target)?.name || record.target),
          row('Ресурс', scope.resource), row('Допуск действует до', date(scope.deadline)));
        const reviewed = scope.risk !== 'critical' || criticalReview === record.id;
        const confirm = makeButton(reviewed ? (scope.risk === 'critical' ? 'Подтвердить критическое действие' : 'Подтвердить действие')
          : 'Проверить критическое действие', () => {
          if (!reviewed) { criticalReview = record.id; render(); return; }
          criticalReview = null;
          submit({ id: record.id, target: record.target, code: record.code, confirm: true });
        }, 'icc-control-run');
        confirm.disabled = !!pending || refreshing || Date.now() >= scope.deadline * 1000;
        details.append(confirm);
      }
      if (record.error) details.append(row('Ошибка', errorLabels[record.error] || 'Ошибка исполнения', 'bad'));
      const result = resultView(record);
      if (result) details.append(result);
      return details;
    });
    const refresh = makeButton('Обновить', update, 'icc-text-button');
    const retry = pending && !submitting && !accessCode ? makeButton('Повторить тот же запрос', () => submit(pending), 'icc-text-button') : null;
    const unlock = transport.unlock && accessCode === 401 && !credentialPending
      ? makeButton('Вход оператора', requestCredential, 'icc-control-run') : null;
    const enroll = transport.enroll && !credentialPending && [401, 403, 412].includes(accessCode) ? makeButton('Код регистрации', () => {
      enrollment = transport.enroll();
      if (!enrollment) message = 'Для регистрации нужна защищённая блокировка экрана Android';
      render();
    }, 'icc-text-button') : null;
    workspace.replaceChildren(
      group('Операции', element('div', 'icc-control-toolbar', chooser, refresh), status, unlock, enroll,
        enrollment ? el('code', 'icc-enrollment', enrollment) : null, retry,
        ...actionRows, loaded && !actions.length ? empty('Для этого узла нет доступных операций') : null),
      group('Журнал операций', ...history, loaded && !history.length ? empty('Журнал пока пуст') : null),
    );
  }

  function schedule() {
    clearTimeout(timer);
    if (!view.isConnected || document.hidden || credentialPending) return;
    if (entries.some(item => busy(item.state))) timer = setTimeout(update, 1500);
    else if (transport.unlock && accessCode === 0) timer = setTimeout(update, loaded ? 15_000 : 5000);
  }

  function clearAccess(statusCode) {
    accessCode = statusCode;
    operations = []; entries = []; loaded = false;
    message = statusCode === 401 ? 'Подтвердите вход с помощью блокировки экрана Android'
      : 'Устройство не имеет действующего допуска';
  }

  async function update() {
    if (!transport || refreshing || submitting || credentialPending || !view.isConnected) return;
    refreshAfterCredential = false;
    refreshing = true;
    const viewedRevision = revision;
    try {
      const frame = await transport.list();
      if (revision !== viewedRevision) return;
      accessCode = 0; enrollment = '';
      operations = frame.operations;
      entries = frame.entries;
      loaded = true;
      if (pending && entries.some(entry => entry.id === pending.id
          && (!pending.confirm || entry.state !== 'awaiting-confirmation'))) pending = null;
      message = pending ? 'Ответ не получен. Повтор использует тот же идентификатор.' : '';
    } catch (error) {
      if (revision === viewedRevision) {
        if ([401, 403, 412].includes(error.status)) clearAccess(error.status);
        else message = 'Журнал и каталог сейчас недоступны';
      }
    } finally {
      refreshing = false;
      render();
      if (refreshAfterCredential) update();
      else schedule();
    }
  }

  async function submit(request) {
    if (submitting || refreshing) return;
    revision++;
    pending = request;
    submitting = true;
    message = request.confirm ? 'Отправляется подтверждение' : 'Отправляется запрос';
    render();
    try {
      const record = await transport.request(request);
      entries = [record, ...entries.filter(entry => entry.id !== record.id)].slice(0, 30);
      pending = null;
      message = '';
    } catch (error) {
      if ([401, 412].includes(error.status)) {
        clearAccess(error.status);
      } else if (error.status === 403) {
        pending = null;
        message = 'Сервер отклонил действие. Проверьте срок допуска и обновите каталог.';
      } else if (error.status === 409 || error.status === 422) {
        pending = null;
        message = error.status === 409 ? 'Узел занят другой операцией' : 'Операция отклонена';
      } else {
        message = 'Ответ не получен. Повтор использует тот же идентификатор.';
      }
    } finally {
      submitting = false;
      render();
      if (refreshAfterCredential) update();
      else schedule();
    }
  }

  function requestCredential() {
    revision++;
    credentialPending = true;
    message = 'Введите код экрана в системном окне ICC. При блокировке телефона запрос прервётся.';
    render();
    transport.unlock();
  }

  if (transport?.unlock) window.onIccOperatorUnlock = ok => {
    credentialPending = false;
    revision++;
    refreshAfterCredential = ok;
    if (ok) {
      accessCode = 0;
      message = 'Подтверждение принято. Загружается каталог операций.';
    } else {
      clearAccess(401);
      message = 'Вход прерван. Снова откройте системное окно и подтвердите вход в нём.';
    }
    render();
    if (ok) update();
  };
  if (transport?.unlock) document.addEventListener('visibilitychange', () => {
    if (!document.hidden && view.isConnected) update();
  });
  render();
  return { view, update };
}
