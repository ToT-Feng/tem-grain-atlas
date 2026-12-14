
"""Shared lattice geometry for the working preview and export selection."""
import math
from itertools import combinations

ORIGIN=(0,0,0)

def add(a,b):
    return tuple(x+y for x,y in zip(a,b))

def key(a,b):
    return tuple(sorted((a,b)))

def lattice_geometry(result, use_selected=False):
    a,opposite,b=result['trip']
    origin=tuple((x+y)/2 for x,y in zip(a,opposite))
    h,k=tuple(result['h']),tuple(result['k'])
    positions={tuple(indices):tuple(point) for point,indices in result['spots']}
    positions.update({ORIGIN:origin,h:tuple(a),k:tuple(b),tuple(-x for x in h):tuple(opposite)})
    if not use_selected:
        near=sorted((hkl for hkl in positions if hkl!=ORIGIN),key=lambda hkl:math.dist(origin,positions[hkl]))[:28]
        choices=[]
        for first,second in combinations(near,2):
            diagonal=add(first,second)
            if diagonal==ORIGIN or diagonal not in positions:
                continue
            p,q=positions[first],positions[second]
            u,v=(p[0]-origin[0],p[1]-origin[1]),(q[0]-origin[0],q[1]-origin[1])
            a_len,b_len=math.hypot(*u),math.hypot(*v)
            if min(a_len,b_len)<2 or abs(u[0]*v[1]-u[1]*v[0])<.4*a_len*b_len:
                continue
            closure=math.dist((p[0]+q[0]-origin[0],p[1]+q[1]-origin[1]),positions[diagonal])
            if closure>max(2,min(a_len,b_len)*.08):
                continue
            choices.append((a_len+b_len+.28*abs(a_len-b_len)+2*closure,first,second))
        if choices:
            _,h,k=min(choices,key=lambda item:item[0])
    a,b=positions[h],positions[k]
    grid={}
    for i in (-1,0,1):
        for j in (-1,0,1):
            hkl=tuple(i*x+j*y for x,y in zip(h,k))
            grid[i,j]=hkl
            # Grid nodes share the same affine basis. Measured spot coordinates
            # remain separately available in the experimental/theoretical overlay.
            positions[hkl]=tuple(origin[q]+i*(a[q]-origin[q])+j*(b[q]-origin[q]) for q in (0,1))
    edges={}
    for i,j in grid:
        for neighbor in ((i+1,j),(i,j+1)):
            if neighbor in grid:
                first,second=grid[i,j],grid[neighbor]
                edges[key(first,second)]=(positions[first],positions[second])
    cell=(ORIGIN,h,add(h,k),k)
    frame={key(a,b) for a,b in zip(cell,cell[1:]+cell[:1])}
    return positions,edges,cell,frame

def kept_geometry(group, result, more=False, working=False):
    points,edges,cell,frame=lattice_geometry(result,use_selected=working or group.get('manual_basis',False))
    lines={tuple(tuple(hkl) for hkl in pair) for pair in result['export_lines']} if 'export_lines' in result else frame
    if 'export_indices' in result:
        labels={tuple(hkl) for hkl in result['export_indices']}
    else:
        labels=set(cell)
        if more:
            labels.update(tuple(hkl) for _,hkl in result['spots'])
        labels.difference_update(tuple(hkl) for hkl in result.get('hidden_indices',group.get('hidden',[])))
    return points,edges,cell,lines,labels

