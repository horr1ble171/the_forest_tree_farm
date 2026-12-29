import React, {memo,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Keyboard,ChevronDown,Check,RotateCcw,X,ArrowLeftRight} from 'lucide-react';

const [catalogue,defaults]=__KEY_CATALOGUE__;
const valid=new Set(catalogue);
const actions={toggle:'Старт и остановка',mode:'Сменить режим',overlay:'Показать оверлей',
  esp:'Метки деревьев',far:'Дальние деревья',rescan:'Обновить список деревьев',exit:'Закрыть программу'};
const labels={
  Mouse1:'ЛКМ',Mouse2:'ПКМ',Mouse3:'СКМ',Mouse4:'Мышь 4',Mouse5:'Мышь 5',
  Escape:'Esc',Space:'Пробел',Backspace:'Backspace',PageUp:'PgUp',PageDown:'PgDn',
  ArrowLeft:'←',ArrowRight:'→',ArrowUp:'↑',ArrowDown:'↓',
  ShiftLeft:'L Shift',ShiftRight:'R Shift',ControlLeft:'L Ctrl',ControlRight:'R Ctrl',
  AltLeft:'L Alt',AltRight:'R Alt',MetaLeft:'L Win',MetaRight:'R Win',
  ContextMenu:'Меню',CapsLock:'Caps Lock',PrintScreen:'PrtSc',ScrollLock:'ScrLk',
  Backquote:String.fromCharCode(96),Minus:'-',Equal:'=',BracketLeft:'[',BracketRight:']',
  Backslash:'\\',Semicolon:';',Quote:"'",Comma:',',Period:'.',Slash:'/',IntlBackslash:'ISO \\',
  NumLock:'Num Lock',NumpadAdd:'Num +',NumpadSubtract:'Num -',NumpadMultiply:'Num *',
  NumpadDecimal:'Num .',NumpadDivide:'Num /',NumpadComma:'Num ,',
  AudioVolumeMute:'Без звука',AudioVolumeDown:'Тише',AudioVolumeUp:'Громче',
  MediaTrackNext:'След. трек',MediaTrackPrevious:'Пред. трек',MediaStop:'Стоп',MediaPlayPause:'Пуск / пауза',
  LaunchMail:'Почта',MediaSelect:'Медиа',LaunchApp1:'Прил. 1',LaunchApp2:'Прил. 2',
  BrowserBack:'Назад',BrowserForward:'Вперёд',BrowserRefresh:'Обновить',BrowserStop:'Стоп веб',
  BrowserSearch:'Поиск',BrowserHome:'Главная',BrowserFavorites:'Избранное'
};
export const keyLabel=key=>labels[key]??key.replace(/^Numpad/,'Num ');
const groups=[
  ['Функциональные',6,/^F([1-9]|1[0-2])$/],
  ['Мышь',5,/^Mouse/],
  ['Управление',4,/^(Escape|Tab|Space|Backspace|Enter|Insert|Delete|Home|End|Page|Arrow|Clear)/],
  ['Модификаторы и системные',4,/^(Control|Shift|Meta|Alt|Pause|Print|Context|Caps|Scroll)/],
  ['Буквы',7,/^[A-Z]$/],['Цифры',5,/^\d$/],
  ['Цифровой блок',4,/^Num/],
  ['Знаки',6,/^(Back|Minus|Equal|Bracket|Semi|Quote|Comma|Period|Slash|Intl)/],
  ['Дополнительные',6,/^F\d+$/],['Мультимедиа и браузер',3,/.*/]
];
const rest=new Set(catalogue);
const sections=groups.map(([name,cols,pattern])=>{
  const keys=[...rest].filter(k=>pattern.test(k));
  for (const key of keys) rest.delete(key);
  return {name,cols,keys};
}).filter(g=>g.keys.length);

function physicalKey({code,key}){
  if(/^Key[A-Z]$/.test(code)) return code.slice(3);
  if(/^Digit[0-9]$/.test(code)) return code.slice(5);
  if(code==='NumpadEnter') return 'Enter';
  if(/^Numpad(\d|Decimal)$/.test(code)&&/^(Arrow|Home|End|Insert|Delete|Clear|Page)/.test(key)) return key;
  return valid.has(code)?code:key;
}

// Place the menu in the WebView itself. No native popup, worker round-trip or timer.
function usePopup(){
  const [popup,setPopup]=useState(null);
  const panel=useRef(null);
  function close(focus=false){
    if(focus) popup?.trigger.focus({preventScroll:true});
    setPopup(null);
  }
  function toggle(trigger,id){
    if(popup?.id===id) {close();return;}
    const r=trigger.getBoundingClientRect();
    const below=innerHeight-r.bottom, above=r.top, gap=7;
    const style={right:Math.max(10,innerWidth-r.right),maxHeight:Math.max(below,above)-gap-12};
    if(below>=above) style.top=r.bottom+gap;
    else style.bottom=innerHeight-r.top+gap;
    setPopup({id,trigger,style});
  }
  function triggerProps(id){
    return {
      'aria-expanded':popup?.id===id,
      onPointerDown:e=>{if(e.pointerType==='mouse'&&e.button===0) toggle(e.currentTarget,id);},
      onClick:e=>{if(!e.detail||e.nativeEvent.pointerType!=='mouse') toggle(e.currentTarget,id);}
    };
  }
  useLayoutEffect(()=>{
    if(!popup)return;
    const dismiss=()=>setPopup(null);
    const outside=e=>{
      if(!panel.current?.contains(e.target)&&!popup.trigger.contains(e.target))dismiss();
    };
    const scroll=e=>{if(e.target instanceof Element && e.target.contains(popup.trigger)) dismiss();};
    document.addEventListener('pointerdown',outside,true);
    document.addEventListener('scroll',scroll,true);
    window.addEventListener('blur',dismiss);
    window.addEventListener('resize',dismiss);
    return ()=>{
      document.removeEventListener('pointerdown',outside,true);
      document.removeEventListener('scroll',scroll,true);
      window.removeEventListener('blur',dismiss);
      window.removeEventListener('resize',dismiss);
    };
  },[popup]);
  return {popup,panel,triggerProps,close};
}

function KeyMenu({keys,popup,panel,close,choose}){
  const [notice,setNotice]=useState('');
  const selected=keys[popup.id];
  useLayoutEffect(()=>{
    function capture(e){
      if(e.isComposing)return;
      e.preventDefault();
      e.stopPropagation();
      if(e.repeat)return;
      if(e.key==='Escape'){close(true);return;}
      const key=physicalKey(e);
      if(valid.has(key))choose(key);
      else setNotice('Выберите кнопку из списка');
    }
    document.addEventListener('keydown',capture,true);
    return ()=>document.removeEventListener('keydown',capture,true);
  },[popup,keys]);
  function mouse(e){
    // Left-click selects a tile. The other four buttons can also be pressed directly.
    if(e.button<1||e.button>4)return;
    e.preventDefault();
    choose(['','Mouse3','Mouse2','Mouse4','Mouse5'][e.button]);
  }
  return createPortal(
    <div ref={panel} data-key-menu="" role="dialog" aria-label={actions[popup.id]} style={popup.style}
         className="popup keyMenu" onPointerDown={mouse} onContextMenu={e=>e.preventDefault()}>
      <div className="keyCapture">
        <Keyboard/>
        <div><strong>Нажмите клавишу</strong>
          <span>{notice||'или выберите кнопку ниже'}</span></div>
        <button aria-label="Отменить назначение" title="Отмена (Esc)" onClick={()=>close(true)}><X/></button>
      </div>
      <div className="keyList">
        {sections.map(({name,cols,keys:ids})=>
          <div className="keyGroup" role="group" aria-label={name} key={name}>
            <div className="keyCaption">{name}</div>
            <div className="keyGrid" style={{'--cols':cols}}>
              {ids.map(id=>{
                const other=Object.keys(keys).find(action=>keys[action]===id&&action!==popup.id);
                return <button key={id} data-key={id} aria-pressed={selected===id} className={other?'assigned':''}
                  title={other?'Поменять местами с «'+actions[other]+'»':keyLabel(id)}
                  onClick={()=>choose(id)}>{keyLabel(id)}</button>;
              })}
            </div>
          </div>)}
      </div>
    </div>,document.body);
}

export const KeyBindings=memo(function KeyBindings({keys,patch}){
  const {popup,panel,triggerProps,close}=usePopup();
  const [active,setActive]=useState(keys);
  const [swapped,setSwapped]=useState('');
  useLayoutEffect(()=>setActive(keys),[keys]);
  function update(next){
    setActive(next);
    patch({keys:next});
  }
  function choose(key){
    const name=popup.id;
    close(true);
    if(active[name]===key)return;
    const other=Object.keys(active).find(action=>active[action]===key);
    const next={...active,[name]:key};
    if(other)next[other]=active[name];
    setSwapped(other?'«'+actions[other]+'» теперь на '+keyLabel(next[other]):'');
    update(next);
  }
  return <section className="bindings">
    <h2><Keyboard/>Горячие клавиши</h2>
    {Object.entries(actions).map(([id,label])=>
      <div key={id} className="row binding">
        {label}
        <button data-action={id} aria-label={label} aria-haspopup="dialog"
            className="menuTrigger" {...triggerProps(id)}>
          {keyLabel(active[id])}<ChevronDown/>
        </button>
      </div>)}
    <button className="plain" onClick={()=>{setSwapped('');update(defaults);}}>
      <RotateCcw/>Вернуть стандартные клавиши
    </button>
    {popup&&<KeyMenu {...{popup,panel,close,choose}} keys={active}/>}
    {swapped&&!popup&&<SwapNote message={swapped} clear={setSwapped}/>}
  </section>;
},(old,next)=>old.patch===next.patch&&Object.keys(actions).every(k=>old.keys[k]===next.keys[k]));

function SwapNote({message,clear}){
  React.useEffect(()=>{
    const timer=setTimeout(()=>clear(''),2400);
    return ()=>clearTimeout(timer);
  },[message,clear]);
  return createPortal(<div role="status" className="swapNote"><ArrowLeftRight/>{message}</div>,document.body);
}

const filters={all:'Все события',cut:'Деревья',warn:'Предупреждения'};
export const EventFilter=memo(function EventFilter({value,onChange}){
  const {popup,panel,triggerProps,close}=usePopup();
  function pick(key){onChange(key);close(true);}
  useLayoutEffect(()=>{
    if(!popup)return;
    const items=[...panel.current.querySelectorAll('button')];
    items[Object.keys(filters).indexOf(value)].focus({preventScroll:true});
    function keyboard(e){
      const offset=({ArrowDown:1,ArrowUp:-1})[e.key];
      if(offset!==undefined){
        e.preventDefault();
        items[(items.indexOf(document.activeElement)+offset+items.length)%items.length].focus();
      }else if(e.key==='Escape'){
        e.preventDefault();e.stopPropagation();close(true);
      }else if(e.key==='Tab')close(true);
    }
    document.addEventListener('keydown',keyboard,true);
    return ()=>document.removeEventListener('keydown',keyboard,true);
  },[popup,value]);
  return <>
    <button aria-label="Фильтр событий" aria-haspopup="menu" className="menuTrigger" {...triggerProps('filter')}>
      {filters[value]}<ChevronDown/>
    </button>
    {popup&&createPortal(<div ref={panel} style={popup.style} className="popup filterMenu" role="menu">
      {Object.entries(filters).map(([id,label])=>
        <button key={id} data-filter={id} role="menuitemradio" aria-checked={value===id}
          onClick={()=>pick(id)}>{label}{id===value&&<Check/>}</button>)}
    </div>,document.body)}
  </>;
});
