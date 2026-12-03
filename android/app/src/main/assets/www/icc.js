// The ICC presentation uses the existing PhoneBox Remote WebView and bridge.
import { createIccControl, nativeIccTransport } from './icc-control.js';

const sections = [
  ['overview','house','Обзор'], ['nodes','server','Узлы'], ['hardware','cpu','Оборудование'],
  ['analytics','chart-column','Аналитика'], ['network','network','Сеть'], ['services','layers','Сервисы'],
  ['beget','hard-drive','Beget'], ['events','calendar-days','События'], ['control','sliders-horizontal','Управление'],
  ['future','bot','Codex'],
];
const periods = [['1h','1 час'],['6h','6 часов'],['24h','24 часа'],['7d','7 дней'],['30d','30 дней']];
const metrics = [['temperature','Температуры','°C'],['cpu','CPU','%'],['ram','RAM','%'],
  ['network','Трафик','Мбит/с'],['availability','Доступность опроса','%'],['latency','Время опроса','мс']];
const states = {connected:'Связь установлена',reconnecting:'Восстановление связи',stale:'Данные устарели',unavailable:'Сервер недоступен'};
const finite = Number.isFinite;
const num = (n, digits = 0) => finite(n) ? n.toLocaleString('ru-RU',{maximumFractionDigits:digits}) : '—';
const withUnit = (n, unit, precision = 1) => finite(n) ? num(n,precision) + ' ' + unit : '—';
const rate = n => withUnit(finite(n) ? n*8/1e6 : null, 'Мбит/с',2);
const bytes = n => withUnit(finite(n) ? n/2**30 : null, 'ГиБ',2);
const time = n => finite(n) ? new Date(n*1000).toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}) : '—';
const uptime = n => finite(n) ? (Math.floor(n/86400) ? Math.floor(n/86400)+' д ' : '') + Math.floor(n%86400/3600)+' ч' : '—';
const ramUsed = n => finite(n.ram) && n.ram > 0 && finite(n.available) ? 100 * (1-n.available/n.ram) : null;
const statusTone = n => n.state === 'ok' ? 'ok' : n.level === 'error' ? 'bad' : 'warn';
const sensorName = s => {
  if (s.startsWith('soc_thermal')) return 'SoC';
  if (s.startsWith('k10temp/')) return 'CPU · Tctl';
  if (s.startsWith('amdgpu/')) return 'GPU · Edge';
  if (s.startsWith('nvme/')) {
    const suffix = s.split('/').pop();
    return suffix === 'temp1_input' ? 'NVMe · Composite' : 'NVMe · '+suffix.replace('_input','');
  }
  return s.replaceAll('_thermal', ' thermal').replaceAll('_',' ');
};

export function createIcc(root, {api, icon, bridge, controlTransport}) {
  const el = (tag, cls, text) => {
    const element = document.createElement(tag);
    if (cls) element.className = cls;
    if (text != null) element.textContent = text;
    return element;
  };
  const element = (tag, cls, ...parts) => {
    const node = el(tag,cls);
    for (const part of parts) if (part != null) node.append(part);
    return node;
  };
  const glyph = name => {
    const span = el('span','icc-glyph');
    span.setAttribute('aria-hidden','true');
    span.append(icon(name));
    return span;
  };
  const makeButton = (name, onClick, cls='', symbol='') => {
    const button = el('button',cls);
    button.type='button';
    if(symbol) button.append(glyph(symbol));
    button.append(el('span','',name));
    button.addEventListener('click',onClick);
    return button;
  };
  const group = (title, ...children) => element('section','icc-card',el('h2','',title),...children);
  const row = (label,value,cls='') => element('div','icc-row',el('span','',label),el('strong',cls,value));
  const dot = tone => el('i','icc-dot '+tone);
  const stat = (n) => element('span','icc-state',dot(statusTone(n)),el('span','',n.status));
  const empty = text => el('p','icc-empty',text);
  let dashboard = null, section='overview', nodeId='', period='24h', metric='temperature';
  let lastData = '', chartTimer = 0;
  const history = new Map(), requests = new Map(), charts = new Map();
  const nav = el('nav','icc-nav');
  nav.setAttribute('aria-label','Разделы ICC');
  const main = el('main','icc-main');
  main.tabIndex = -1;
  const indicator = el('span','icc-transport',states.reconnecting);
  indicator.setAttribute('role','status');
  const phoneBattery = el('span','icc-battery');
  const settings = makeButton('Экран',showSettings,'icc-screen','settings');
  settings.setAttribute('aria-label','Экран');
  const header = element('header','icc-header',
    element('div','icc-brand',element('span','icc-logo',glyph('layers')),
      element('div','',el('strong','','ICC'),el('span','','Infrastructure Control Center'))),
    element('div','icc-head-actions',indicator,phoneBattery,settings));
  for (const [id,symbol,label] of sections) {
    const b=makeButton(label,()=>go(id),'icc-nav-button',symbol);
    b.dataset.section=id;
    nav.append(b);
  }
  const frame=element('div','icc-frame',nav,main);
  root.replaceChildren(header,frame);
  const settingsDialog = el('dialog','icc-dialog');
  root.append(settingsDialog);
  const validNodes = () => dashboard?.nodes || [];
  const selectedNode = () => validNodes().find(n=>n.id===nodeId);
  const focusNode = () => (selectedNode()?.active && selectedNode()) || validNodes().find(n=>n.role==='home-server'&&n.active) || validNodes().find(n=>n.active);
  const control = createIccControl({el, element, group, row, empty, makeButton, transport: controlTransport ?? nativeIccTransport(bridge),
    targets: () => [...validNodes(), ...(dashboard?.sites || [])]});
  function go(where,id='') {
    if (where==='beget' && metric==='temperature') metric='cpu';
    section=where; nodeId=id; main.scrollTop=0; render();
    if (where==='control') control.update();
  }
  function cardHeading(n) {
    return element('div','icc-card-heading',element('div','icc-name',glyph(n.kind==='router'?'radio-tower':'server'),el('h2','',n.name)),stat(n));
  }
  function ring(value,label) {
    const p=el('div','icc-ring');
    p.style.setProperty('--ring-value', (finite(value)?Math.min(100,Math.max(0,value)):0)+'%');
    return element('div','icc-gauge',element('div','icc-ring-frame',p,el('b','',withUnit(value,'%'))),el('span','',label));
  }
  function hardwareCard(n) {
    const best = (match) => n.temperature.find(x=>match(x.id));
    const a=best(s=>s.startsWith('k10temp')||s.startsWith('soc_thermal'));
    const b=best(s=>s.startsWith('amdgpu'));
    const c=best(s=>s.startsWith('nvme')&&s.endsWith('temp1_input'));
    const card=element('article','icc-card icc-hardware-card',cardHeading(n),
      element('div','icc-meta',el('span','','Аптайм '+uptime(n.uptime)),makeButton('Подробнее',()=>go('hardware',n.id),'icc-text-button','chevron-right')),
      element('div','icc-rings',ring(n.cpu,'CPU'),ring(ramUsed(n),'RAM'),n.kind!=='router'?ring(n.gpu,'GPU'):null),
      element('div','icc-chips',
        a?element('div','icc-chip',glyph('thermometer'),el('span','',sensorName(a.id)),el('strong','',withUnit(a.value,'°C'))):null,
        b?element('div','icc-chip',glyph('thermometer'),el('span','','GPU · Edge'),el('strong','',withUnit(b.value,'°C'))):null,
        c?element('div','icc-chip',glyph('hard-drive'),el('span','','NVMe'),el('strong','',withUnit(c.value,'°C'))):null,
        n.kind==='router'?element('div','icc-chip',glyph('network'),el('span','','↓ / ↑'),el('strong','',rate(n.rx)+' / '+rate(n.tx))):null));
    return card;
  }
  function compact(n) {
    const button=el('button','icc-card icc-node');
    button.type='button';
    button.append(element('span','icc-node-title',glyph(n.kind==='router'?'radio-tower':'server'),el('strong','',n.name)),stat(n));
    if(n.active) button.append(element('span','icc-node-metrics',el('span','','CPU '+withUnit(n.cpu,'%')),
      el('span','','RAM '+withUnit(ramUsed(n),'%')),finite(n.latency)?el('span','',withUnit(n.latency*1000,'мс')+' опрос'):null));
    button.addEventListener('click',()=>go('nodes',n.id));
    return button;
  }
  function siteBlock() {
    return group('Сайты',...dashboard.sites.map(s=>row(s.name,
      [s.http!=null?'HTTP '+s.http:s.status,finite(s.latency)?withUnit(s.latency*1000,'мс'):null].filter(Boolean).join(' · '),
      statusTone(s))));
  }
  function restic(n) {
    const v=n?.backup;
    const status = v?.readable===1 ? 'Снимок найден' : v?.readable===0 ? 'Репозиторий недоступен или пуст' : 'Нет свежих данных';
    return group('Резервное копирование · Restic',row('Репозиторий',status,v?.readable===1?'ok':'warn'),
      row('Последний снимок',time(v?.last)), ...((v?.smart || []).map(d=>row('SMART · '+d.id,d.value===1?'OK':'Ошибка',d.value===1?'ok':'bad'))),
      ...((v?.standby || []).map(d=>row('SMART · '+d.id,'Диск в режиме ожидания','warn'))));
  }
  function events(max=18) {
    const entries = dashboard.events.slice(0,max);
    return group('Журнал событий', ...(entries.length ? entries.map(event=>
      row(time(event.at),event.name+' · '+event.status,statusTone(event))) : [empty('Нет событий в журнале')]));
  }
  function overview() {
    const ns=validNodes();
    const online=ns.filter(n=>n.state==='ok').length;
    const active=ns.filter(n=>n.active).length;
    const degraded=[...ns.filter(n=>n.active),...dashboard.sites].filter(n=>n.state!=='ok');
    const down=ns.filter(n=>n.active&&n.state!=='ok').length;
    const last=Math.max(...[...ns,...dashboard.sites].map(n=>n.last||0));
    const kpi = (label,value,symbol) => element('div','icc-kpi',glyph(symbol),el('b','',value),el('span','',label));
    return element('div','icc-stack',el('h1','','Обзор инфраструктуры'),
      element('div','icc-kpis',kpi('Доступно узлов',online+' / '+active,'server'),
        kpi('Сайты онлайн',dashboard.sites.filter(s=>s.state==='ok').length+' / '+dashboard.sites.length,'globe'),
        kpi('Проблемы',degraded.filter(n=>n.level==='error').length,'circle-x'),
        kpi('Предупреждения',degraded.filter(n=>n.level!=='error').length,'warn')),
      element('div','icc-summary',el('strong','',active===0?'Нет активных проверок':degraded.length?'Есть отклонения':'Проверки в норме'),
        el('span','','Узлы без свежего ответа: '+down),el('span','','Ожидают подключения: '+(ns.length-active)),
        last>0?el('span','','Последний опрос · '+time(last)):null),
      element('div','icc-pair',...ns.filter(n=>['home-server','router'].includes(n.role)).map(hardwareCard)),
      chartBlock(focusNode(),true),
      group('Узлы инфраструктуры',element('div','icc-nodes',...ns.map(compact))),
      element('div','icc-pair',events(6),restic(ns.find(n=>n.backup))));
  }
  function detail(n, hardware=false) {
    return element('div','icc-stack',
      element('div','icc-title-row',el('h1','',n.name),makeButton('К списку',()=>go(hardware?'hardware':'nodes'),'icc-text-button')),
      hardwareCard(n),
      element('div','icc-pair',
        group('Ресурсы',row('Доступно RAM',bytes(n.available)),row('Всего RAM',bytes(n.ram)),
          row('Частота CPU · policy0',withUnit(finite(n.cpuHz)?n.cpuHz/1e9:null,'ГГц',2)),
          n.kind==='router'?null:row('Частота GPU',withUnit(finite(n.gpuHz)?n.gpuHz/1e6:null,'МГц')),
          n.kind==='router'?null:row('Средняя мощность GPU',withUnit(n.gpuWatts,'Вт')),
          row('Успешный опрос',time(n.last))),
        group('Температуры',...(n.temperature.length?n.temperature.map(s=>row(n.kind==='router'?sensorName(s.id):s.name,withUnit(s.value,'°C'))):[empty('Нет данных датчиков')]))),
      element('div','icc-pair',
        group('Файловые системы',...(n.disk.length?n.disk.map(d=>row(d.name,bytes(d.available)+' свободно / '+bytes(d.size))):[empty('Нет данных дисков')])),
        group('Системные службы',...(n.services.length?n.services.map(s=>row(s.name,
          s.up===1?'Активна':s.up===0?'Остановлена':'Нет данных',s.up===1?'ok':s.up===0?'bad':'warn')):[empty('Службы не заданы в реестре')]))),
      n.backup?restic(n):null,
      links(n), n.active?chartBlock(n):null);
  }
  function links(n) {
    const rows=n.links.map(i=>{
      const details = [i.state==='up'?'Поднят':i.state==='down'?'Опущен':null,
        finite(i.speed)?withUnit(i.speed,'Мбит/с'):null,'↓ '+bytes(i.rx),'↑ '+bytes(i.tx),
        'Ошибки '+num(i.errors),'Дропы '+num(i.drops)].filter(Boolean);
      return row(i.name,details.join(' · '));
    });
    return group('Сетевые интерфейсы',row('Текущая скорость',rate(n.rx)+' ↓  /  '+rate(n.tx)+' ↑'),
      ...(rows.length?rows:[empty('Нет данных интерфейсов')]));
  }
  function topology() {
    const ns=validNodes(), center=ns.find(n=>n.role==='central');
    const connected=ns.filter(n=>n!==center);
    const item = n=>{
      const via=ns.find(x=>x.id===n.via);
      return element('div','icc-edge',compact(n),el('small','',
        n.active?(via?'Через '+via.name:'Сбор с A1')+(finite(n.latency)?' · '+withUnit(n.latency*1000,'мс'):''):'Ожидает подключения'));
    };
    return element('div','icc-stack',el('h1','','Сеть'),
      group('Топология сбора метрик',center?element('div','icc-hub',compact(center)):null,
        element('div','icc-branches',...connected.map(item))),
      group('VPN и туннели',empty('Сквозная проверка VPN отсутствует. Ниже — наблюдаемые счётчики и процессы.'),
        ...ns.flatMap(n=>n.tunnels.map(t=>row(n.name+' · '+t.name,'↓ '+bytes(t.rx)+' / ↑ '+bytes(t.tx)))),
        ...ns.filter(n=>n.kind==='router').flatMap(n=>n.services.map(s=>row(n.name+' · '+s.name,s.up===1?'Процесс активен':s.up===0?'Процесс остановлен':'Нет данных')))),
      group('Дропы и время опроса',empty('Дропы интерфейса и длительность SSH-опроса. Потери на всём маршруте и сетевой RTT не измеряются.'),
        ...ns.filter(n=>n.active).map(n=>row(n.name,
          [finite(n.latency)?withUnit(n.latency*1000,'мс'):'—',n.links.find(i=>i.name===n.wan)?.drops!=null?'дропы '+num(n.links.find(i=>i.name===n.wan).drops):null].filter(Boolean).join(' · ')))));
  }
  function beget() {
    const ns=validNodes().filter(n=>n.group==='beget');
    return element('div','icc-stack',el('h1','','Сравнение Beget'),
      group('Текущее состояние',element('div','icc-nodes',...ns.map(compact)),
        ...ns.map(n=>row(n.name,'↓ '+rate(n.rx)+' · ↑ '+rate(n.tx)+' · опрос '+withUnit(finite(n.latency)?n.latency*1000:null,'мс')))),
      ns.length?chartBlock(ns.find(n=>n.id===nodeId)||ns[0],false,ns):empty('В реестре нет серверов Beget'));
  }
  function chartBlock(n,preview=false,choices=null) {
    if (!n) return group('История · Prometheus',empty('Нет активного узла'));
    const picked=metric;
    const controls=el('div','icc-chart-controls');
    const choose=(caption,values,selected,onChange)=>{
      const select=el('select','icc-select');
      select.setAttribute('aria-label',caption);
      for(const [key,label] of values) {
        const option=el('option','',label); option.value=key; select.append(option);
      }
      select.value=selected;
      select.onchange=()=>{select.blur();onChange(select.value)};
      controls.append(select);
    };
    if (choices) choose('Узел',choices.map(x=>[x.id,x.name]),n.id,v=>{nodeId=v;render()});
    choose('Показатель',metrics.map(([id,text])=>[id,text]),picked,v=>{metric=v;render()});
    choose('Период',periods,period,v=>{period=v;render()});
    const target=el('div','icc-chart-content');
    const key=[n.id,picked,period].join('/');
    const chart={key,container:target,metric:picked};
    charts.set(key,chart);
    const cached=history.get(key);
    if(cached) paintChart(chart,cached);
    else target.append(empty('Загрузка истории…'));
    loadHistory(key);
    return element('section','icc-card icc-chart-card',
      element('div','icc-card-heading',element('div','icc-name',glyph('chart-column'),el('h2','',preview?'История · Prometheus':n.name+' · История')),controls),target);
  }
  function loadHistory(key) {
    const cached=history.get(key);
    if((cached && Date.now()-cached.at < 90000)||requests.has(key)) return;
    const [id,field,range]=key.split('/');
    const q=new URLSearchParams({node:id,metric:field,period:range});
    const p=api('/push?'+q.toString()).then(data=>{
      const record={data,at:Date.now()};
      history.set(key,record);
      if(history.size>24) history.delete(history.keys().next().value);
      if(charts.has(key)) paintChart(charts.get(key),record);
    }).catch(()=>{
      if(!cached && charts.has(key)) charts.get(key).container.replaceChildren(empty('История пока недоступна'),makeButton('Повторить',()=>loadHistory(key),'icc-text-button'));
    }).finally(()=>requests.delete(key));
    requests.set(key,p);
  }
  function paintChart(view,record) {
    const {container,metric:field}=view, {data}=record;
    const sets = Array.isArray(data.series)?data.series.filter(s=>s.points?.length):[];
    if(!sets.length){container.replaceChildren(empty('За этот период точек нет')); return}
    const palette=['#35efdd','#ad91f4','#f7cb64','#6da6ec','#7be28d','#ee8eb5','#98b2b8','#75c6ff'];
    const canvas=el('canvas','icc-chart');
    canvas.setAttribute('role','img');
    canvas.setAttribute('aria-label','Исторический график '+metrics.find(m=>m[0]===field)[1]);
    const d=field==='network'?8/1e6:1;
    const unit = metrics.find(m=>m[0]===field)[2];
    const points = sets.flatMap(s=>s.points.map(p=>p[1]*d));
    const fixed=field==='cpu'||field==='ram'||field==='availability';
    const lo=fixed?0:Math.min(0,Math.floor(Math.min(...points)/10)*10);
    const hi=fixed?100:Math.max(1,Math.ceil(Math.max(...points)/10)*10);
    const legend=element('div','icc-legend',...sets.map((s,i)=>{
      const title=s.name==='icc_receive_bytes_per_second'?'Входящий':s.name==='icc_transmit_bytes_per_second'?'Исходящий':
        field==='temperature'?sensorName(s.name):metrics.find(m=>m[0]===field)[1];
      const label=el('span','',title+' · '+withUnit(s.points[s.points.length-1][1]*d,unit));
      label.style.color=palette[i%palette.length];
      return label;
    }));
    container.replaceChildren(canvas,legend);
    requestAnimationFrame(()=>{
      if(!canvas.isConnected) return;
      const box=canvas.getBoundingClientRect(), ratio=Math.min(2,window.devicePixelRatio||1);
      const w=box.width,h=box.height;
      if(!w||!h) return;
      canvas.width=Math.floor(w*ratio);canvas.height=Math.floor(h*ratio);
      const c=canvas.getContext('2d');c.scale(ratio,ratio);c.font='11px system-ui';
      const x0=32,x1=w-12,y0=10,y1=h-24;
      const x=t=>x0+(x1-x0)*(t-data.start)/(data.end-data.start);
      const y=v=>y1-(y1-y0)*(v-lo)/(hi-lo);
      for(let i=0;i<=4;i++){
        const Y=y0+(y1-y0)*i/4;
        c.strokeStyle='#27414a';c.beginPath();c.moveTo(x0,Y);c.lineTo(x1,Y);c.stroke();
        c.fillStyle='#9eb2bb';c.fillText(num(hi-(hi-lo)*i/4,1),0,Y+4);
      }
      const label = t => new Date(t*1000).toLocaleString('ru-RU',data.end-data.start>86400?
        {day:'numeric',month:'short'}:{hour:'2-digit',minute:'2-digit'});
      for (let i=0;i<=3;i++) {
        const t=data.start+(data.end-data.start)*i/3;
        c.fillStyle='#9eb2bb';const text=label(t);
        c.fillText(text,Math.min(x(t),w-c.measureText(text).width),h-3);
      }
      sets.forEach((s,i)=>{
        c.strokeStyle=palette[i%palette.length];c.fillStyle=c.strokeStyle;c.lineWidth=1.7;c.beginPath();
        let prior=null;
        for(const [t,v] of s.points) {
          if(prior==null || t-prior>data.step*1.5)c.moveTo(x(t),y(v*d));
          else c.lineTo(x(t),y(v*d));
          prior=t;
        }
        c.stroke();
        if(s.points.length===1)c.fillRect(x(s.points[0][0])-1,y(s.points[0][1]*d)-1,3,3);
      });
    });
  }
  function render() {
    if(!dashboard)return;
    if(main.contains(document.activeElement)&&['SELECT','INPUT'].includes(document.activeElement.tagName)) return;
    charts.clear();
    nav.querySelectorAll('button').forEach(b=>{
      if(b.dataset.section===section)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');
    });
    let body;
    switch(section) {
      case 'nodes': body=selectedNode()?detail(selectedNode()):element('div','icc-stack',el('h1','','Узлы'),
        group('Реестр',element('div','icc-nodes',...validNodes().map(compact))));break;
      case 'hardware': body=selectedNode()?detail(selectedNode(),true):element('div','icc-stack',el('h1','','Оборудование'),
        ...validNodes().filter(n=>n.role==='home-server'||n.role==='router').map(n=>detail(n,true)));break;
      case 'analytics': body=element('div','icc-stack',el('h1','','Аналитика'),chartBlock(focusNode(),false,validNodes().filter(n=>n.active)));break;
      case 'network': body=topology();break;
      case 'services': body=element('div','icc-stack',el('h1','','Сервисы'),siteBlock(),restic(validNodes().find(n=>n.backup)),
        group('Системные службы',...validNodes().flatMap(n=>n.services.map(s=>row(n.name+' · '+s.name,
          s.up===1?'Активна':s.up===0?'Остановлена':'Нет данных',s.up===1?'ok':s.up===0?'bad':'warn')))));break;
      case 'beget': body=beget();break;
      case 'events': body=element('div','icc-stack',el('h1','','События'),events());break;
      case 'control': body=control.view;break;
      case 'future': body=element('div','icc-stack',el('h1','','Codex'),
        group('Codex', bridge?.iccOpenCodex ? makeButton('Открыть Codex', () => bridge.iccOpenCodex(), 'icc-control-run') : empty('Нужна версия приложения с нативным Codex')),
        group('Автоматизация',empty('Сценарии автоматизации запланированы')));break;
      default: body=overview();
    }
    if (body === main.firstElementChild) return;
    const scroll=main.scrollTop;
    main.replaceChildren(body);main.scrollTop=scroll;
  }
  function updateBattery() {
    if(root.hidden||document.hidden)return;
    try {
      const b=JSON.parse(bridge?.battery()||'{}');
      const model=typeof b.model==='string'?b.model.trim().slice(0,80):'';
      const valid=finite(b.level)&&b.level>=0&&b.level<=100;
      phoneBattery.textContent=valid?[b.level+'%',finite(b.temp)&&b.temp>0?withUnit(b.temp,'°C'):null].filter(Boolean).join(' · '):'';
      phoneBattery.title=valid?(b.plugged?(model||'Устройство')+' на зарядке':'Аккумулятор '+(model||'устройства')):'Аккумулятор '+(model||'устройства')+': нет данных';
    } catch (_) { phoneBattery.textContent=''; phoneBattery.title='Аккумулятор устройства: нет данных'; }
  }
  function showSettings() {
    const home=el('input');
    home.type='checkbox';home.checked=localStorage.getItem('icc-home-option')==='true';
    home.onchange=()=>{
      localStorage.setItem('icc-home-option',String(home.checked));
      try { bridge?.setHomeScreen?.(home.checked); } catch (_) {}
    };
    const orientation=el('select','icc-select');
    orientation.setAttribute('aria-label','Ориентация');
    for(const [key,label] of [['auto','Автоматически'],['portrait','Вертикально'],['landscape','Горизонтально']]) {
      const option=el('option','',label);option.value=key;orientation.append(option);
    }
    orientation.value=localStorage.getItem('icc-orientation')||'auto';
    orientation.onchange=()=>{
      localStorage.setItem('icc-orientation',orientation.value);
      bridge?.setOrientation?.(orientation.value);
      settingsDialog.close();
    };
    settingsDialog.replaceChildren(el('h2','','Стационарный экран'),
      element('label','icc-setting',el('span','','Ориентация'),orientation),
      row('Аккумулятор',phoneBattery.textContent||'Нет данных'),
      element('label','icc-setting',home,el('span','','Предлагать PhoneBox как домашний экран')),
      empty('Для запуска после загрузки выберите PhoneBox домашним экраном в Android. Яркость и ночной режим контролирует PhoneBox.'),
      makeButton('Закрыть',()=>settingsDialog.close(),'icc-text-button'));
    settingsDialog.showModal();
  }
  window.addEventListener('resize',()=>{
    clearTimeout(chartTimer);
    chartTimer=setTimeout(()=>{
      for(const chart of charts.values()) {
        const cached=history.get(chart.key);
        if(cached)paintChart(chart,cached);
      }
    },100);
  });
  setInterval(updateBattery,30000);
  return {
    update(value,version) {
      if(!value || !Array.isArray(value.nodes) || version===lastData) return;
      dashboard=value; lastData=version;
      root.hidden=false; document.body.classList.add('icc-active');
      render();
      try { bridge?.setOrientation?.(localStorage.getItem('icc-orientation')||'auto'); } catch (_) {}
      const homePref=localStorage.getItem('icc-home-option');
      if(homePref!==null) try { bridge?.setHomeScreen?.(homePref==='true'); } catch (_) {}
      updateBattery();
    },
    status(value) {
      const label=states[value]||states.reconnecting;
      if(indicator.textContent!==label)indicator.textContent=label;
      if(indicator.dataset.status!==value)indicator.dataset.status=value;
    },
  };
}
