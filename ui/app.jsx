import React, { useEffect, useRef, useState } from 'react';
import {createRoot} from 'react-dom/client';
import {MotionConfig, motion} from 'framer-motion';
import {Settings, Square, Play, FolderOpen, CircleDot,
        Zap, Timer, Trees, Radio,
        ScanLine, TriangleAlert, Clock, SlidersHorizontal,
        Logs, PanelsTopLeft, MapPin, Axe, LocateFixed} from 'lucide-react';
import './style.css';
import Topography from './Topography.jsx';
import {KeyBindings, EventFilter, keyLabel} from './menus.jsx';

// Keep the GPU context and camera alive across navigation and live player updates.
const accent = getComputedStyle(document.documentElement).getPropertyValue('--gold').trim();
const Terrain = React.memo(function Terrain(){
  return <Topography className="terrain" color={accent} lineCount={22} lineWidth={1.2}
    elevation={1} foreground={0.2} tilt={32} speed={0.25} direction="forward"
    glow={0.6} depthOfField={0.4} fog={0.35} hoverEffect="none" clickEffect="pulse"
    majorLines scale={1} detail={0.35} morph={0.2} brightness={1} markers="none"
    glitch={0} opacity={1} mouseInteraction mouseRadius={1} mouseStrength={0.6}
    parallax={0.32} intro lightMode={false}/>;
});

const bridge = window.chrome?.webview;
const post = (type, options = {}) => bridge?.postMessage({type, ...options});
const windowAction = action => post('window', {action});
const spring = {type:'spring',stiffness:420,damping:35};
const patch = patch=>post('settings',{patch});
const topics = {home:'Управление',hud:'Оверлей',log:'Журнал'};
const labels = {waiting:'Ожидание игры',connecting:'Подключение',ready:'Игра подключена',error:'Ошибка связи'};
const modes = [
 ['rings',Radio,'Вокруг точки старта','По кольцам от места запуска'],
 ['nearest',LocateFixed,'Ближайшее дерево','От текущей позиции игрока']
];
const clock = seconds => [Math.floor(seconds/3600), Math.floor(seconds/60)%60, Math.floor(seconds)%60]
    .map(n=>String(n).padStart(2,'0')).join(':');
const meters = value => value == null ? '—' : value.toFixed(1).replace('.',',') + ' м';
const kbd = key => <kbd>{keyLabel(key)}</kbd>;

function Logo(){
  return <div className="brand">
    <svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="14" fill="var(--gold)"/>
      <path d="M32 8L45 27H39L50 39H43L54 51H35V56H29V51H10L21 39H14L25 27H19Z" fill="#121314"/></svg>
    <div>FOREST <b>FARM</b></div></div>;
}
function IconButton({title,icon:Icon,onClick,extra='',...props}) {
  return <button className={'icon '+extra} title={title} aria-label={title} onClick={onClick} {...props}><Icon/></button>;
}
const captionIcons = {
  minimize: 'M1 6.5h10',
  maximize: 'M1.5 1.5h9v9h-9z',
  restore: 'M3.5 3.5V1.5h7v7h-2 M1.5 3.5h7v7h-7z',
  close: 'M1.5 1.5l9 9m0-9-9 9'
};
function CaptionButton({action, title, icon=action}) {
  return <button className={action} aria-label={title} title={title} onClick={()=>windowAction(action)}>
    <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" aria-hidden="true">
      <path d={captionIcons[icon]}/>
    </svg>
  </button>;
}
function ResizeEdges(){
  return <div className="resize-edges" aria-hidden="true">
    {['n','s','e','w','ne','nw','se','sw'].map(edge=>
      <i key={edge} className={edge} onPointerDown={event=>{
        if(event.button!==0) return;
        event.preventDefault();
        event.stopPropagation();
        windowAction('resize-'+edge);
      }}/>)}
  </div>;
}
function Header({page,go,phase,host}){
  const header = useRef(null);
  useEffect(()=>{
    // Let Windows hit-test the real maximize button at any UI size or DPI.
    const bar=header.current, button=bar.querySelector('.maximize');
    const observer=new ResizeObserver(()=>{
      const {x,y,width,height}=button.getBoundingClientRect();
      post('maximizeBounds',{x,y,width,height});
    });
    observer.observe(bar);
    observer.observe(button);
    return ()=>observer.disconnect();
  },[]);
  return <header ref={header}>
    <Logo/>
    <nav>{Object.entries(topics).map(([id,title])=>
      <button key={id} onClick={()=>go(id)} aria-current={page===id?'page':undefined}>
        {title}{page===id && <motion.i layoutId="line" transition={spring}/>}
      </button>)}</nav>
    <div className={'connection '+phase}><span className="dot"/>{labels[phase]}</div>
    <IconButton title="Настройки" icon={Settings} onClick={()=>go(page==='settings'?'home':'settings')} extra="gear" aria-pressed={page==='settings'}/>
    <div className="win" data-max-hover={host.maxHover || undefined}>
      <CaptionButton title="Свернуть" action="minimize"/>
      <CaptionButton title={host.maximized?'Восстановить':'Развернуть'} action="maximize" icon={host.maximized?'restore':'maximize'}/>
      <CaptionButton title="Закрыть" action="close"/>
    </div>
  </header>;
}
function Home({s,d,patch}) {
  const active = d.enabled || d.pending;
  const canStart = d.phase==='ready' && !!d.hwnd;
  const hint = d.phase==='waiting' ? 'Запустите The Forest и загрузите мир' :
      d.enabled && d.activeMode!==s.mode ? 'Режим сменится со следующего дерева' :
      canStart && !active && !d.axe && d.status==='Готов к запуску' ? 'Возьмите топор в игре' : d.status;
  return <div className="home">
    <div className="row title"><h1>Режим рубки</h1>
      <button className="plain" onClick={()=>patch({mode:s.mode==='rings'?'nearest':'rings'})}>
        Сменить режим {kbd(s.keys.mode)}
      </button>
    </div>
    <div className="modes">
      {modes.map(([id,Icon,label,note])=>
        <motion.button whileTap={{scale:0.985}} data-mode={id} key={id} onClick={()=>patch({mode:id})}
            aria-pressed={s.mode===id} className="mode">
          <div className="row">
            <div className="symbol"><Icon strokeWidth={1.8}/></div>
            <i className="radio">{s.mode===id&&<motion.i transition={spring} layoutId="active-mode"/>}</i>
          </div>
          <div><h3>{label}</h3><span>{note}</span></div>
        </motion.button>)}
    </div>
    <div className="stats">
      <div><label><Trees/>Срублено</label><strong>{d.cuts}</strong></div>
      <div><label><Timer/>Время работы</label><strong>{clock(d.elapsed)}</strong></div>
    </div>
    <div className="actions">
      <div className={'hint '+(d.phase==='error'?'warn':'')} role="status" title={hint}>{hint}</div>
      <motion.button className={'run '+(active?'active':'')} whileTap={{scale:.98}}
         disabled={!active&&!canStart} onClick={()=>post(active?'stop':'start')}>
        {active?<Square fill="currentColor"/>:<Play fill="currentColor"/>}
        {d.pending?'Отменить запуск':active?'Остановить':'Запустить'}{kbd(s.keys.toggle)}
      </motion.button>
    </div>
  </div>;
}
function Switch({name,checked,change,disabled=false,hotkey}) {
  return <button className="row switch" aria-label={name} role="switch" aria-checked={checked} disabled={disabled}
      onClick={()=>change(!checked)}><span>{name}{hotkey&&kbd(hotkey)}</span>
    <i><motion.i initial={false} animate={{x:checked?'100%':'0%'}} transition={spring}/></i></button>;
}
function Range({name,id,min,max,unit=' м',s,draft,commit,disabled=false}){
  const raw = s[id], value = Math.max(min,raw);
  const finish = e=>commit(id, Number(e.currentTarget.value));
  return <label className="range">
    <span className="row">{name}<strong>{value}{unit}</strong></span>
    <input type="range" min={min} max={max} value={value} disabled={disabled} aria-label={name}
      style={{'--fill':(value-min)/(max-min)*100+'%'}}
      onChange={e=>draft(id,Number(e.target.value))} onPointerUp={finish} onPointerCancel={finish}
      onKeyUp={finish} onBlur={finish}/>
  </label>;
}
function OverlayOptions(props){
  const {s,patch}=props;
  const toggle=(id,name,disabled=false)=><Switch key={id} name={name} hotkey={s.keys[id]} checked={s[id]}
      disabled={disabled} change={value=>patch({[id]:value})}/>;
  return <div className="full options">
    <div className="row title"><h1>Оверлей</h1>{toggle('overlay','Показывать в игре')}</div>
    <div className="columns">
      <section>
        <h2><PanelsTopLeft/>Панель</h2>
        {toggle('panel','Статус и режим')}
        {toggle('bars','Здоровье и выносливость',!s.panel)}
        <div className="row position">Положение
          <div>{Object.entries({tl:'Вверху слева',tr:'Вверху справа',bl:'Внизу слева',br:'Внизу справа'}).map(([p,label])=>
            <button key={p} aria-pressed={p===s.position} aria-label={label} title={label} onClick={()=>patch({position:p})}/>)}</div></div>
        <Range {...props} name="Масштаб панели" id="scale" min={75} max={150} unit="%"/>
        <Range {...props} name="Непрозрачность фона" id="opacity" min={50} max={100} unit="%"/>
      </section>
      <section>
        <h2><MapPin/>Метки</h2>
        {toggle('target','Текущее дерево')}
        {toggle('esp','Другие деревья')}
        {toggle('far','Дальние деревья',!s.esp)}
        {toggle('enemies','Предупреждения о врагах')}
        <p>Отключение меток не влияет на выбор цели и обход врагов.</p>
      </section>
    </div>
  </div>;
}
const Preferences=React.memo(function Preferences(props){
  const {s,d,patch}=props;
  return <div className="full settings">
    <div className="row title"><h1>Настройки</h1>
      <button className="plain" disabled={d.phase!=='ready'} onClick={()=>post('rescan')}><ScanLine/>Обновить деревья {kbd(s.keys.rescan)}</button></div>
    <div className="columns">
      <section>
        <h2><SlidersHorizontal/>Параметры рубки</h2>
        <Range {...props} name="Радиус поиска" id="radius" min={24} max={240}/>
        <Range {...props} name="Ширина кольца" id="ringWidth" min={4} max={40}/>
        <Range {...props} name="Дистанция до врагов" id="enemyRadius" min={25} max={60}/>
        <h2><Zap/>Выносливость</h2>
        <Range {...props} name="Пауза при значении ниже" id="staminaMin" min={10} max={40} unit=""/>
        <Range {...props} name="Возобновить при значении" id="staminaResume" min={s.staminaMin+1} max={80} unit=""/>
      </section>
      <KeyBindings keys={s.keys} patch={patch}/>
    </div>
  </div>;
},(prev,next)=>{
  // Live player frames don't change these controls. Repaint only for a
  // connection, slider, or binding change, even if a menu is open.
  return prev.d.phase===next.d.phase&&
    ['radius','ringWidth','enemyRadius','staminaMin','staminaResume'].every(k=>prev.s[k]===next.s[k])&&
    Object.keys(prev.s.keys).every(k=>prev.s.keys[k]===next.s.keys[k])&&prev.drafts===next.drafts;
});
function Log({d}){
  const [filter,select]=useState('all');
  const events=d.events.filter(e=>filter==='all'||(filter==='cut'?e.kind==='cut':e.kind==='warn'||e.kind==='error'));
  return <div className="full log">
    <div className="row title"><h1>Журнал сеанса</h1>
      <button className="plain" onClick={()=>windowAction('logs')}><FolderOpen/>Папка журналов</button></div>
    <div className="columns">
      <section>
        <h2><Axe/>Сейчас</h2>
        <div className="current">{d.status}</div>
        {Object.entries({'В руках':d.item||'—','Цель':d.tree||'—','До цели':meters(d.distance),
           'Ударов по дереву':d.swings??0,'Ближайший враг':meters(d.nearestEnemy),
           'Срублено':d.cuts,'Время работы':clock(d.elapsed)}).map(([k,v])=>
             <div key={k} className="row info">{k}<b>{v}</b></div>)}
      </section>
      <section>
        <div className="row"><h2><Logs/>События</h2>
          <EventFilter value={filter} onChange={select}/></div>
        <div className="events">
         {events.length===0?<div className="empty"><Clock/>Пока нет событий</div>:events.map((e,i)=>
            <div className={'event '+e.kind} key={i}><time>{e.time}</time>
              {e.kind==='cut'?<Trees/>:e.kind==='info'?<CircleDot/>:<TriangleAlert/>}<span>{e.text}</span></div>)}
        </div>
      </section>
    </div>
  </div>;
}
function App() {
  const [page,go]=useState('home');
  const [host,setHost]=useState({});
  const [data,setData]=useState(null);
  const [drafts,setDrafts]=useState({});
  const pending=useRef({});
  useEffect(()=>{
    function receive({data:v}){
      if(v?.type==='host') setHost(v);
      if(v?.type!=='state'||!v.settings) return;
      setData(v);
      const done=[];
      for(const [key,value] of Object.entries(pending.current)){
        if(value===v.settings[key]){ delete pending.current[key]; done.push(key); }
      }
      if(done.length) setDrafts(old=>Object.fromEntries(Object.entries(old).filter(([id])=>!done.includes(id))));
    }
    function back(e){ if(e.key==='Escape'&&!e.defaultPrevented&&!e.repeat) go('home'); }
    bridge?.addEventListener('message',receive);
    window.addEventListener('keydown',back);
    post('sync');
    return ()=>{ bridge?.removeEventListener('message',receive); window.removeEventListener('keydown',back); };
  },[]);
  useEffect(()=>{ if(data) document.getElementById('root').dataset.ready='true'; },[!!data]);
  const d=host.error?{...data,phase:'error',status:host.error,enabled:false,pending:false}:data;
  const draft=(id,value)=>{ delete pending.current[id]; setDrafts(old=>({...old,[id]:value})); };
  function commit(id,value){
    if(!(id in drafts)||pending.current[id]===value) return;
    if(data.settings[id]===value && !(id in pending.current)){
      setDrafts(old=>{const next={...old};delete next[id];return next;});
    }else{
      pending.current[id]=value;
      patch({[id]:value});
    }
  }
  const props={d,s:{...data?.settings,...drafts},drafts,draft,commit,patch};
  const Body=({home:Home,hud:OverlayOptions,settings:Preferences,log:Log})[page];
  return <MotionConfig reducedMotion="user">
    <Terrain/>
    <Header page={page} go={go} phase={d?.phase||'connecting'} host={host}/>
    {!host.maximized && <ResizeEdges/>}
    {host.error?<div className="fatal"><TriangleAlert/>{host.error}<button className="plain" onClick={()=>windowAction('logs')}>Открыть журналы</button></div>:
     !data?<div className="splash"><Logo/><span>Подключение…</span></div>:
    <main>
      <motion.div key={page} className="content" initial={page==='settings'?false:{y:8}} animate={{y:0}} transition={{duration:.2,ease:'easeOut'}}>
        <Body {...props}/>
      </motion.div>
    </main>}
  </MotionConfig>;
}
createRoot(document.getElementById('root')).render(<App/>);
