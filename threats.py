"""Conservative NPC danger geometry for harvesting (avoidance only)."""
from dataclasses import dataclass
import math
from navigation import Obstacle, distance, segment_distance


@dataclass(frozen=True)
class Enemy:
    key: str
    pos: tuple
    name: str = 'hostile'


class ThreatMap:
    # Distances in horizontal world metres, with separate chop and route margins.
    tree_radius = 25.0
    path_radius = 23.0
    flee_radius = 20.0
    resume_radius = 28.0
    vertical_range = 8.0

    def __init__(self):
        self.enemies = []
        self.status = 'unavailable'

    def update(self, snapshot):
        self.status = snapshot.get('status','unavailable')
        self.enemies = []
        seen=set()
        for raw in snapshot.get('enemies',()):
            p=raw.get('pos'); key=str(raw.get('id',''))
            if key and key not in seen and p and len(p)==3 and all(math.isfinite(v) for v in p):
                seen.add(key)
                self.enemies.append(Enemy(key, tuple(p), str(raw.get('name','hostile'))))

    def relevant(self, pos):
        return [e for e in self.enemies if abs(e.pos[1]-pos[1]) <= self.vertical_range]

    def nearest(self, pos):
        return min((math.hypot(e.pos[0]-pos[0], e.pos[2]-pos[2]) for e in self.relevant(pos)), default=float('inf'))

    def tree_safe(self, pos):
        return self.nearest(pos) >= self.tree_radius

    def obstacles(self, pos):
        # Never shrink an enemy exclusion zone just because the player is near it.
        return [Obstacle(e.pos[0],e.pos[2],self.path_radius,'enemy',e.pos[1]) for e in self.relevant(pos)
                if math.hypot(e.pos[0]-pos[0],e.pos[2]-pos[2]) <= 100.]

    def escape_segment_safe(self, player, goal):
        a=(player[0],player[2]); b=goal
        for e in self.relevant(player):
            ep=(e.pos[0],e.pos[2]); d=distance(a,ep); near=segment_distance(a,b,ep)
            if near < min(d,self.path_radius)-.12:
                return False
        return True

    def escape_waypoint(self, player, static_obstacles, navigator):
        """Choose an accessible step that increases clearance without crossing enemies."""
        a=(player[0],player[2]); before=self.nearest(player)
        candidates=[]
        for length in (14.,9.,5.,2.8):
            for i in range(32):
                theta=i*math.tau/32
                b=(a[0]+math.sin(theta)*length,a[1]+math.cos(theta)*length)
                if not navigator.clear_segment(a,b,static_obstacles) or not self.escape_segment_safe(player,b):
                    continue
                end=(b[0],player[1],b[1]); clearance=self.nearest(end)
                if clearance < before+.65:
                    continue
                candidates.append((clearance+.03*length,b))
        return max(candidates,key=lambda x:x[0])[1] if candidates else None
