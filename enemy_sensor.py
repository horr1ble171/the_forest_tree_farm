"""Read-only runtime enemy discovery. No fixed enemy-specific offsets.

Uses actual Mono class metadata, validated live native transforms, optional
SceneTracker/controller enemy lists and periodic non-blocking heap refresh.
Class names are candidates, not a guarantee of coverage for every build.
"""
import math
import struct
import threading
import time


def ptr(x):
    return isinstance(x,int) and 0x10000 <= x < 0x7fffffffffff


def norm(s):
    return ''.join(c for c in s.lower() if c.isalnum())


ACTORS = {'mutantai','mutantscriptsetup','mutanthealth','mutantmotor','mutantaicontroller',
          'creepyai','creepymutantai','mutantbabyai','mutantbaby','mutantgirlai','bossmutantai',
          'cannibalai','enemyai'}
HOLDERS = {'scenetracker','mutantcontroler','mutantcontroller','mutantmanager','enemymanager','enemytracker'}
LISTS = {'allenemies','allcurrentenemies','activeenemies','allactiveenemies','closeenemies',
         'allcloseenemies','allmutants','activeallmutants','activemutants','currentmutants',
         'currentenemies','allcurrentmutants','spawnedmutants','spawnedenemies','allcreepies'}
HOSTILE_TOKENS = ('mutant','cannibal','creepy','armsy','virginia','cowman','skinny','mutantbaby')
EXCLUDED_TOKENS = ('corpse','ragdoll','deadbody','effigy','spawner','dummy','poolholder','player')


class EnemySensor:
    def __init__(self, reader):
        self.r=reader
        self.actors={};self.holders={};self.static_lists=[]
        self.actor_objs=set();self.holder_objs=set()
        self.last_scan=0.;self.next_refresh=0.;self.next_poll=0.
        self.snapshot={'status':'unavailable','enemies':[],'sources':[]}
        self.worker=None;self.result=None;self.generation=0;self.closed=False
        self.next_meta=0.;self.actor_validated=False;self.last_valid_actor=0.

    def prepare(self):
        """Resolve candidate types/fields only from the loaded runtime."""
        r=self.r; actors={};holders={};static=[]
        for (_,name),klass in r.classes('Assembly-CSharp').items():
            nm=norm(name)
            if nm not in ACTORS and nm not in HOLDERS:
                continue
            fs=r.fields_rt(klass);vt=r.get_vt(klass)
            if nm in ACTORS and vt:
                checks=[]
                for fname,f in fs.items():
                    k=norm(fname)
                    if f.get('static') or not 0x10 <= f['off'] <= 0x2000:
                        continue
                    kind=f.get('kind')
                    if k in ('dead','isdead','isdying','death') and kind==2:
                        checks.append((f['off'],'dead','<?'))
                    elif k in ('health','currenthealth','hitpoints','hp') and kind in (8,12,13):
                        checks.append((f['off'],'hp',{8:'<i',12:'<f',13:'<d'}[kind]))
                actors[vt]=(name,checks)
            if nm in HOLDERS:
                offs=[]
                for fname,f in fs.items():
                    if norm(fname) not in LISTS:
                        continue
                    if f.get('static'):
                        addr=r.static_addr_rt(klass,fname)
                        if ptr(addr):static.append((name+'.'+fname,addr))
                    elif vt and 0x10 <= f['off'] <= 0x2000:
                        offs.append((name+'.'+fname,f['off']))
                if vt and offs:holders[vt]=offs
        self.actors,self.holders,self.static_lists=actors,holders,static
        return set(actors)|set(holders)

    def accept_scan(self, groups, now):
        self.actor_objs={o for vt,objs in groups.items() if vt in self.actors for o in objs}
        self.holder_objs={o for vt,objs in groups.items() if vt in self.holders for o in objs}
        self.last_scan=now
        self.next_refresh=now+12.
        self.next_poll=0.

    def _background(self, vts, generation):
        # Independent read-only handle; main loop remains responsive while scanning.
        mem=None
        try:
            mem=type(self.r.m)(self.r.m.pid)
            raw=self.r.scan_vtables(vts, mem=mem)
            groups={vt:[] for vt in vts}
            for o in raw:
                vt=mem.u64(o)
                if vt in groups:groups[vt].append(o)
            self.result=(generation,groups,time.time())
        except Exception:
            self.result=(generation,None,time.time())
        finally:
            if mem is not None:mem.close()

    def _schedule(self, now):
        if self.result is not None:
            gen,groups,done=self.result;self.result=None
            if gen==self.generation and groups is not None:
                self.accept_scan(groups,done)
        if now>=self.next_refresh and (self.worker is None or not self.worker.is_alive()):
            vts=set(self.actors)|set(self.holders)
            self.next_refresh=now+12.
            if vts and not self.closed:
                self.worker=threading.Thread(target=self._background,args=(vts,self.generation),daemon=True,name='enemy-scan')
                self.worker.start()

    def reset(self):
        self.generation+=1;self.actor_validated=False;self.last_valid_actor=0.;self.actor_objs.clear();self.holder_objs.clear();self.last_scan=0.
        self.next_refresh=0.;self.next_poll=0.;self.snapshot={'status':'scanning','enemies':[],'sources':[]}

    def close(self):
        self.closed=True;self.generation+=1

    def _list(self,obj):
        """Validate array/List metadata and bounded length before reading references."""
        r=self.r;m=r.m
        if not ptr(obj):return None
        name=r.cls_name_of(obj)
        arr=obj;size=None
        if name.startswith('List`') or name=='List':
            k=r.cls_klass_of(obj);fs=r.fields_rt(k)
            fi,fn=fs.get('_items'),fs.get('_size')
            if not fi or not fn:return None
            arr=m.u64(obj+fi['off']);size=m.i32(obj+fn['off'])
        if not ptr(arr):return None
        arr_name=r.cls_name_of(arr)
        if not arr_name.endswith('[]'):return None
        n=m.u64(arr+0x18)
        if not 0<=n<=4096 or (size is not None and not 0<=size<=n):return None
        n=n if size is None else size
        data=m.rpm(arr+0x20,8*n) if n else b''
        if len(data)!=8*n:return None
        return [v for v in struct.unpack(f'<{n}Q',data) if ptr(v)] if n else []

    def _get_list_entries(self):
        r=self.r;m=r.m;refs=set();sources=[]
        addresses=list(self.static_lists)
        for o in list(self.holder_objs):
            vt=m.u64(o)
            if vt in self.holders and ptr(m.u64(o+0x10)):
                addresses.extend((name,o+off) for name,off in self.holders[vt])
        for name,addr in addresses:
            entries=self._list(m.u64(addr))
            if entries is not None:
                sources.append(name);refs.update(entries)
        return refs,sources

    def _actor_info(self,obj,from_list=False):
        r=self.r;m=r.m;vt=m.u64(obj)
        if vt in self.actors:
            ng=r.nat_go_of_comp(obj)
        elif from_list and r.cls_name_of(obj)=='GameObject':
            ng=m.u64(obj+0x10)
        elif from_list and r.cls_name_of(obj)=='Transform':
            ng=r.nat_go_of_comp(obj)
        else:return None
        if not ptr(ng):return None
        name=r.nat_name(ng) or ''
        lower=norm(name)
        if not name or any(k in lower for k in EXCLUDED_TOKENS):return None
        # A list entry must either be enemy-specific by name or expose a resolved AI component.
        comps=[obj] if vt in self.actors else []
        comps.extend(mo for mo,_,_ in r.comps_of_nat_go(ng) if m.u64(mo) in self.actors and mo!=obj)
        if not comps and not (from_list and any(k in lower for k in HOSTILE_TOKENS)):return None
        dead=False;verified_health=False
        for mo in comps:
            spec=self.actors.get(m.u64(mo))
            if not spec:continue
            for off,kind,fmt in spec[1]:
                raw=m.rpm(mo+off,struct.calcsize(fmt))
                if len(raw)!=struct.calcsize(fmt):continue
                value=struct.unpack(fmt,raw)[0]
                if kind=='dead' and value:dead=True
                if kind=='hp' and math.isfinite(value) and -1e5<value<1e6:
                    verified_health=True
                    if value<=0:dead=True
        if dead:return None
        tr=r.nat_tr_of_nat_go(ng)
        pos=r.pos_rot_tr(tr)[0] if tr else None
        if not pos or not all(math.isfinite(x) for x in pos) or abs(pos[0])>20000 or abs(pos[2])>20000 or not -1000<pos[1]<5000:return None
        return {'id':hex(ng),'pos':pos,'name':name,'health_checked':verified_health,
                'source':'list' if from_list else 'component'}

    def poll(self, player, now):
        if self.closed:return self.snapshot
        if now>=self.next_meta and (not self.actors or not self.last_scan):
            self.next_meta=now+8.
            try:
                if not self.actors and not self.static_lists:
                    self.r._classes_cache.pop('Assembly-CSharp',None)
                self.prepare()
            except Exception:pass
        self._schedule(now)
        if now<self.next_poll:return self.snapshot
        self.next_poll=now+.25
        refs,sources=self._get_list_entries()
        out={};list_resolved=0
        # Lists supplement the heap cache with newly spawned enemies as soon as available.
        for obj in list(refs)+list(self.actor_objs-refs):
            try:
                info=self._actor_info(obj,obj in refs)
                if info:
                    if obj in refs:list_resolved+=1
                    if obj in self.actor_objs:
                        self.actor_validated=True;self.last_valid_actor=now
                    if math.hypot(info['pos'][0]-player[0],info['pos'][2]-player[2])<=130.:
                        out[info['id']]=info
            except Exception:continue
        age=now-self.last_scan if self.last_scan else None
        list_verified=bool(sources) and (not refs or list_resolved>0)
        status=('ready' if list_verified or (self.actor_validated and self.actors and age is not None and age<35. and now-self.last_valid_actor<35.) else
                ('scanning' if self.worker and self.worker.is_alive() else 'unavailable'))
        self.snapshot={'status':status,'enemies':list(out.values()),'sources':sorted(set(sources+[v[0] for v in self.actors.values()])),
                       'scan_age_s':round(age,2) if age is not None else None,'actor_count':len(self.actor_objs),'actor_validated':self.actor_validated,'list_verified':list_verified}
        return self.snapshot
