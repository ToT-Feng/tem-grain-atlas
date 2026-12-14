
"""Equivalent reindexings for a single solved diffraction pattern."""
from dataclasses import dataclass

import gemmi
import numpy as np

@dataclass
class EquivalentIndices:
    direct: np.ndarray
    reciprocal: np.ndarray
    zone_sign: int=1

    def zone(self,values):
        return (self.zone_sign * (self.direct @ values)).tolist()

    def reflection(self,values):
        return (self.reciprocal @ values).tolist()

def equivalent_indices(space_group,result):
    group=gemmi.find_spacegroup_by_name(str(space_group))
    if group is None:
        return []
    choices={}
    for op in group.operations().sym_ops:
        direct=np.asarray(op.rot,dtype=int)//op.DEN
        reciprocal=np.rint(np.linalg.inv(direct).T).astype(int)
        # Reversing the zone direction leaves the same reciprocal lattice section.
        for sign in (1,-1):
            option=EquivalentIndices(direct,reciprocal,sign)
            identifier=tuple(option.zone(result['zone'])+option.reflection(result['h'])+option.reflection(result['k']))
            choices.setdefault(identifier,option)
    current=tuple(result['zone']+result['h']+result['k'])
    def ordering(identifier):
        zone=identifier[:3]
        return (identifier!=current,zone!=current[:3],sum(v<0 for v in zone),tuple(-abs(v) for v in zone),zone,identifier[3:])
    return [choices[key] for key in sorted(choices,key=ordering)]

def apply_equivalent(group,result,option):
    reflection=option.reflection
    result.update(h=reflection(result['h']),k=reflection(result['k']),zone=option.zone(result['zone']),
                  spots=[[point,reflection(hkl)] for point,hkl in result['spots']])
    if 'export_lines' in result:
        result['export_lines']=[sorted([reflection(hkl) for hkl in pair]) for pair in result['export_lines']]
    if 'export_indices' in result:
        result['export_indices']=[reflection(hkl) for hkl in result['export_indices']]
    hidden=result.get('hidden_indices',group.get('hidden'))
    if hidden is not None:
        result['hidden_indices']=[reflection(hkl) for hkl in hidden]

