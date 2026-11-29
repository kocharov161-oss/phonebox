const categories = {
  diagnostic: 'Диагностика', network: 'Сеть и VPN', sites: 'Сайты', services: 'Системные службы',
  docker: 'Контейнеры Docker', backup: 'Резервное копирование', updates: 'Обновления',
  logs: 'Системный журнал', router: 'Netcraze',
};

const states = {
  queued: 'В очереди', running: 'Выполняется', succeeded: 'Результат получен', failed: 'Ошибка',
  interrupted: 'Выполнение прервано',
};

const errorLabels = {
  'worker-restarted': 'Исполнитель перезапустился', 'worker-unavailable': 'Исполнитель недоступен',
  'observation-unavailable': 'Нет записи наблюдения', 'operation-failed': 'Ошибка при чтении данных',
  'result-too-large': 'Ответ превышает допустимый объём',
};

const labels = {
  observed: 'Время наблюдения', status: 'Статус', http: 'HTTP', latency: 'Время ответа',
  cpu: 'CPU', memory: 'Всего RAM', available: 'Доступно RAM', uptime: 'Аптайм',
  collectionSeconds: 'Длительность опроса', snapshot: 'Последний снимок', readable: 'Репозиторий',
};

const number = value => value.toLocaleString('ru-RU', { maximumFractionDigits: 2 });
const date = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleString('ru-RU') : '—';
const busy = state => state === 'queued' || state === 'running';
const traffic = bytes => Number.isFinite(bytes) ? `${number(bytes / 2**20)} МиБ` : '—';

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
  let pending = null;
  let timer = 0;
  let revision = 0;
  let refreshing = false;
  let submitting = false;

  function resultView(record) {
    const result = record.result;
    if (!result) return null;
    const values = Object.entries(labels).filter(([key]) => Object.hasOwn(result, key)).map(([key, label]) => {
      const value = result[key];
      if (value == null) return row(label, '—');
      switch (key) {
        case 'snapshot': case 'observed': return row(label, date(value));
        case 'cpu': return row(label, `${number(value)} %`);
        case 'latency': case 'collectionSeconds': return row(label, `${number(value * 1000)} мс`);
        case 'memory': case 'available': return row(label, `${number(value / 2**30)} ГиБ`);
        case 'uptime': return row(label, `${number(value / 3600)} ч`);
        case 'readable': return row(label, value === 1 ? 'Снимок найден' : 'Нет подтверждения');
        default: return row(label, String(value));
      }
    });
    const services = (result.services || []).map(service => row(service.name,
      service.up === 1 ? 'Активна' : service.up === 0 ? 'Остановлена' : 'Нет данных'));
    const interfaces = (result.interfaces || []).map(link => row(link.name,
      `↓ ${traffic(link.rx)} · ↑ ${traffic(link.tx)} · дропы ${link.drops ?? '—'}`));
    const tunnels = (result.tunnels || []).map(tunnel => row(tunnel.name,
      `↓ ${traffic(tunnel.rx)} · ↑ ${traffic(tunnel.tx)}`));
    return element('div', '', result.fresh === false ? empty('Наблюдение отсутствует или устарело') : null,
      ...values, ...services, ...interfaces, ...tunnels);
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
    const actions = operations.filter(op => op.target === selected && op.risk === 'read');
    const actionRows = actions.map(op => {
      const run = makeButton('Выполнить', () => submit({ target: op.target, code: op.code,
        id: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''),
      }), 'icc-control-run');
      run.disabled = !!pending || entries.some(item => item.target === selected && busy(item.state));
      run.setAttribute('aria-label', op.name);
      return element('div', 'icc-control-action', element('div', '', el('strong', '', op.name),
        el('small', '', categories[op.category] || op.category)), run);
    });
    const openEntries = new Set(Array.from(workspace.querySelectorAll('details[open]'), details => details.dataset.operation));
    const history = entries.map(record => {
      const details = el('details', 'icc-control-record');
      details.dataset.operation = record.id;
      details.open = openEntries.has(record.id);
      details.append(element('summary', '', element('span', '', el('strong', '', record.name),
        el('small', '', `${byId.get(record.target)?.name || record.target} · ${date(record.created)}`)),
        el('span', '', states[record.state] || record.state)),
      row('Продолжительность', Number.isFinite(record.duration) ? `${number(record.duration)} с` : '—'));
      if (record.error) details.append(row('Ошибка', errorLabels[record.error] || 'Ошибка исполнения', 'bad'));
      const result = resultView(record);
      if (result) details.append(result);
      return details;
    });
    const refresh = makeButton('Обновить', update, 'icc-text-button');
    const retry = pending && !submitting ? makeButton('Повторить тот же запрос', () => submit(pending), 'icc-text-button') : null;
    workspace.replaceChildren(
      group('Операции', element('div', 'icc-control-toolbar', chooser, refresh), status, retry,
        ...actionRows, loaded && !actions.length ? empty('Для этого узла нет доступных операций') : null),
      group('Журнал операций', ...history, loaded && !history.length ? empty('Журнал пока пуст') : null),
    );
  }

  function schedule() {
    clearTimeout(timer);
    if (view.isConnected && !document.hidden && entries.some(item => busy(item.state))) timer = setTimeout(update, 1500);
  }

  async function update() {
    if (!transport || refreshing || submitting || !view.isConnected) return;
    refreshing = true;
    const viewedRevision = revision;
    try {
      const frame = await transport.list();
      if (revision !== viewedRevision) return;
      operations = frame.operations;
      entries = frame.entries;
      loaded = true;
      if (pending && entries.some(entry => entry.id === pending.id)) pending = null;
      message = pending ? 'Ответ не получен. Повтор использует тот же идентификатор.' : '';
    } catch (_) {
      if (revision === viewedRevision) message = 'Журнал и каталог сейчас недоступны';
    } finally {
      refreshing = false;
      render();
      schedule();
    }
  }

  async function submit(request) {
    if (submitting) return;
    revision++;
    pending = request;
    submitting = true;
    message = 'Отправляется запрос';
    render();
    try {
      const record = await transport.request(request);
      entries = [record, ...entries.filter(entry => entry.id !== record.id)].slice(0, 30);
      pending = null;
      message = '';
    } catch (error) {
      if (error.status === 403 || error.status === 409 || error.status === 422) {
        pending = null;
        message = error.status === 409 ? 'Узел занят другой операцией' : 'Операция отклонена';
      } else {
        message = 'Ответ не получен. Повтор использует тот же идентификатор.';
      }
    } finally {
      submitting = false;
      render();
      schedule();
    }
  }

  render();
  return { view, update };
}
