import sys
sys.path.insert(0, r'D:\BISAI\docs\cad')
from mesh import plate_with_holes

tris = plate_with_holes(44, 24, 4, [(0,0,2.8),(8,8,1.6),(-8,8,1.6),(8,-8,1.6),(-8,-8,1.6),(17,0,1.7)])
tol = 1e-3
def key(p): return (round(p[0]/tol), round(p[1]/tol), round(p[2]/tol))
edges = {}
for tri in tris:
    a,b,c = tri
    for (u,v) in ((a,b),(b,c),(c,a)):
        edges[(key(u),key(v))] = edges.get((key(u),key(v)),0)+1
bad = [(u,v) for (u,v),n in edges.items() if n!=1 or (v,u) not in edges]
print('边数', len(edges), '异常', len(bad))
for (u,v) in bad[:8]:
    print('  from', [round(x*tol,3) for x in u], 'to', [round(x*tol,3) for x in v])
