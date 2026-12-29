"""Bounded local 2D navigation, independent of the game process.

Uses known obstacle footprints and short-lived collision observations. There is
no direct raycast API here: position feedback is the fallback for unknown terrain.
Coordinates are world X/Z in metres; only the navigation layer uses this grid.
"""
from dataclasses import dataclass
import heapq
import math


@dataclass(frozen=True)
class Obstacle:
    x: float
    z: float
    radius: float
    source: str = 'tree'
    y: float = 0.0
    expires: float = float('inf')


def distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def segment_distance(a, b, p):
    dx, dz = b[0] - a[0], b[1] - a[1]
    d2 = dx*dx + dz*dz
    t = ((p[0] - a[0])*dx + (p[1] - a[1])*dz) / d2 if d2 > 1e-10 else 0.
    t = max(0., min(1., t))
    return math.hypot(p[0] - a[0] - t*dx, p[1] - a[1] - t*dz)


class LocalNavigator:
    def __init__(self, cell=0.8, lookahead=34.0, margin=12.0):
        self.cell = cell
        self.lookahead = lookahead
        self.margin = margin
        self.learned = []
        self.recent_stump = None

    def forget(self):
        self.learned.clear()
        self.recent_stump = None

    def mark_stump(self, center, now):
        """The falling tree can still obstruct the first steps to the next one."""
        self.recent_stump = Obstacle(center[0], center[2], 2.10, 'stump', center[1], now + 2.5)

    def observe_block(self, player, waypoint, y, now):
        """Record an estimated boundary *ahead*, not an occupied player cell.

        Multiple blocked approaches paint the outside of an unknown boulder.
        Observations expire so temporary logs/debris do not permanently poison the map.
        """
        d = distance(player, waypoint)
        if d < .3:
            return
        lead = min(1.45, max(.7, d * .8))
        x = player[0] + (waypoint[0] - player[0])*lead/d
        z = player[1] + (waypoint[1] - player[1])*lead/d
        self.learned = [o for o in self.learned if o.expires > now]
        # Merge almost identical observations only: different contact points on
        # a long rock must remain a strip of blocked cells, not a single dot.
        for i, o in enumerate(self.learned):
            if abs(o.y-y) < 3 and distance((o.x,o.z),(x,z)) < .6:
                self.learned[i] = Obstacle(x, z, min(1.5, o.radius + .08), 'contact', y, now+240.)
                return
        self.learned.append(Obstacle(x, z, 1.15, 'contact', y, now+240.))
        if len(self.learned) > 400:
            self.learned = self.learned[-400:]

    def collect(self, player, trees, rocks, now):
        """Inflated conservative footprints. Walk on slopes without blocking other vertical layers."""
        px, py, pz = player
        out = []
        if self.recent_stump is not None:
            if self.recent_stump.expires <= now:
                self.recent_stump = None
            elif abs(self.recent_stump.y - py) <= 9.0:
                out.append(self.recent_stump)
        for tree in trees:
            pos = tree.get('pos')
            if (not pos or tree.get('status') not in ('alive', 'cut') or
                    abs(pos[1]-py) > 9.0 or math.hypot(pos[0]-px,pos[2]-pz) > 70.):
                continue
            out.append(Obstacle(pos[0],pos[2],1.05,'tree',pos[1]))
        for rock in rocks:
            pos = rock.get('pos')
            if not pos or abs(pos[1]-py) > 8.0 or math.hypot(pos[0]-px,pos[2]-pz) > 70.:
                continue
            radius = float(rock.get('radius',2.2))
            if math.isfinite(radius) and .8 <= radius <= 9.0:
                out.append(Obstacle(pos[0],pos[2],radius,'rock',pos[1]))
        self.learned = [o for o in self.learned if o.expires > now]
        out.extend(o for o in self.learned if abs(o.y-py) < 5.0 and distance((px,pz),(o.x,o.z)) < 70.)
        # Conservative estimates can overlap the player, who is obviously in
        # navigable space. Shrink that local footprint enough for an escape.
        fixed = []
        for o in out:
            d = distance((px,pz),(o.x,o.z))
            r = min(o.radius, max(0., d-.35))
            if r >= .25:
                fixed.append(Obstacle(o.x,o.z,r,o.source,o.y,o.expires))
        return fixed

    def clear_segment(self, a, b, obstacles, margin=0.):
        for o in obstacles:
            if segment_distance(a,b,(o.x,o.z)) < o.radius + margin - 1e-6:
                return False
        return True

    def _cell(self,p):
        return (round(p[0]/self.cell),round(p[1]/self.cell))

    def _world(self,c):
        return (c[0]*self.cell,c[1]*self.cell)

    def plan(self, start, target, obstacles, reach=2.35):
        """Find a safe polyline to a point within chopping reach, or a local horizon.

        Returns points excluding start, None when no route exists in bounded search.
        Distant destinations are navigated in local chunks, not through an unbounded grid.
        """
        d = distance(start,target)
        if d <= reach:
            return []
        ux, uz = (target[0]-start[0])/d, (target[1]-start[1])/d
        local_goal = d > self.lookahead + reach
        end = ((start[0]+ux*self.lookahead,start[1]+uz*self.lookahead) if local_goal
               else (target[0]-ux*reach,target[1]-uz*reach))
        if self.clear_segment(start,end,obstacles):
            return [end]
        # Local grid with margin around both endpoints; cap work regardless of destination.
        goal_center = end if local_goal else target
        margin = max([self.margin]+[o.radius+7.0 for o in obstacles if o.source=='enemy'])
        min_x = math.floor((min(start[0],goal_center[0])-margin)/self.cell)
        max_x = math.ceil((max(start[0],goal_center[0])+margin)/self.cell)
        min_z = math.floor((min(start[1],goal_center[1])-margin)/self.cell)
        max_z = math.ceil((max(start[1],goal_center[1])+margin)/self.cell)
        relevant = [o for o in obstacles if (min_x*self.cell-o.radius <= o.x <= max_x*self.cell+o.radius and
                                             min_z*self.cell-o.radius <= o.z <= max_z*self.cell+o.radius)]
        blocked = set()
        for o in relevant:
            rr = (o.radius+.12)**2
            x0=max(min_x,math.floor((o.x-o.radius-.12)/self.cell)); x1=min(max_x,math.ceil((o.x+o.radius+.12)/self.cell))
            z0=max(min_z,math.floor((o.z-o.radius-.12)/self.cell)); z1=min(max_z,math.ceil((o.z+o.radius+.12)/self.cell))
            for i in range(x0,x1+1):
                for j in range(z0,z1+1):
                    if (i*self.cell-o.x)**2+(j*self.cell-o.z)**2 < rr:
                        blocked.add((i,j))
        src=self._cell(start)
        blocked.discard(src)
        goals=set()
        gx,gz=self._cell(goal_center)
        rad=2.5 if local_goal else reach
        # A local horizon can fall inside an enemy exclusion circle. Aim for
        # a reachable lateral frontier at roughly the same forward progress.
        if local_goal:
            for o in relevant:
                if o.source=='enemy' and distance(goal_center,(o.x,o.z)) < o.radius+2.5:
                    rad=max(rad,o.radius+3.)
        for i in range(gx-math.ceil(rad/self.cell)-1,gx+math.ceil(rad/self.cell)+2):
            for j in range(gz-math.ceil(rad/self.cell)-1,gz+math.ceil(rad/self.cell)+2):
                c=(i,j); w=self._world(c); dd=distance(w,goal_center)
                progress=(w[0]-start[0])*ux+(w[1]-start[1])*uz
                if (min_x<=i<=max_x and min_z<=j<=max_z and c not in blocked and dd<=rad
                        and (not local_goal or progress>=self.lookahead-3.) and (local_goal or dd>=1.2)):
                    goals.add(c)
        if not goals:
            return None
        def h(c):
            p=self._world(c)
            return max(0., distance(p,goal_center)-rad)/self.cell
        moves=((1,0,1.),(-1,0,1.),(0,1,1.),(0,-1,1.),(1,1,math.sqrt(2)),(1,-1,math.sqrt(2)),(-1,1,math.sqrt(2)),(-1,-1,math.sqrt(2)))
        que=[(h(src),0.,src)]; costs={src:0.}; parent={}; found=None
        visits=0
        while que and visits<12000:
            _,cost,cur=heapq.heappop(que)
            if cost>costs.get(cur,float('inf'))+1e-9: continue
            visits+=1
            if cur in goals:
                found=cur;break
            for di,dj,dc in moves:
                nxt=(cur[0]+di,cur[1]+dj)
                if not (min_x<=nxt[0]<=max_x and min_z<=nxt[1]<=max_z) or nxt in blocked:
                    continue
                if di and dj and ((cur[0]+di,cur[1]) in blocked or (cur[0],cur[1]+dj) in blocked):
                    continue  # never squeeze diagonally through obstacle corners
                # The actual start may lie off-centre in its cell.
                if cur==src and not self.clear_segment(start,self._world(nxt),relevant):
                    continue
                val=cost+dc
                if val+1e-9<costs.get(nxt,float('inf')):
                    costs[nxt]=val;parent[nxt]=cur
                    heapq.heappush(que,(val+h(nxt),val,nxt))
        if found is None:
            return None
        nodes=[];cur=found
        while cur!=src:
            nodes.append(self._world(cur));cur=parent[cur]
        nodes.reverse()
        if not nodes:
            return []
        # Greedy line-of-sight smoothing, checking continuous obstacle bounds.
        # It avoids grid-shaped zig-zags but never shortcuts through a rock.
        path=[]; anchor=start; k=0
        while k<len(nodes):
            chosen=None
            for j in range(len(nodes)-1,k-1,-1):
                if self.clear_segment(anchor,nodes[j],relevant):
                    chosen=j;break
            if chosen is None:
                return None
            path.append(nodes[chosen]);anchor=nodes[chosen];k=chosen+1
        return path
