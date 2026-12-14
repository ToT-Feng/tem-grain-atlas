
import asyncio
import io
import math
from functools import lru_cache
from pathlib import Path

import gemmi
import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, maximum_filter
from scipy.spatial import cKDTree

def cubic(name, a, sg):
    return (name, a, a, a, 90, 90, 90, sg)

def hexagonal(name, a, c):
    return (name, a, a, c, 90, 90, 120, 194)

PHASES = [
    cubic('3C-SiC', 4.3596, 216), hexagonal('4H-SiC', 3.073, 10.053),
    hexagonal('6H-SiC', 3.081, 15.117), cubic('TiC', 4.327, 225),
    ('Ti₂AlNb (O)', 6.09, 9.57, 4.67, 90, 90, 90, 63),
    hexagonal('Ti₃Al', 5.78, 4.65), cubic('B2', 3.23, 221),
    cubic('β', 3.23, 229), cubic('Ti₃AlC', 4.156, 221),
    hexagonal('Ti₃AlC₂', 3.075, 18.58), hexagonal('Ti₂AlC', 3.055, 13.65),
]
HEADERS = ['Phase', 'a (Å)', 'b (Å)', 'c (Å)', 'alpha (°)', 'beta (°)', 'gamma (°)', 'Space group']

def validate_phase(row):
    name, *values, symbol = row
    if not isinstance(name, str) or not name.strip():
        raise ValueError('物相名称为空')
    lengths = tuple(float(x) for x in values)
    group = gemmi.find_spacegroup_by_name(str(symbol))
    if group is None or not all(math.isfinite(x) and x > 0 for x in lengths):
        raise ValueError(f'{name} 的晶胞或空间群无效')
    cell = gemmi.UnitCell(*lengths)
    if not math.isfinite(cell.volume) or cell.volume <= 0:
        raise ValueError(f'{name} 的晶胞体积无效')
    return (name.strip(), *lengths, group.xhm())

def import_phases(path):
    if Path(path).suffix.lower() == '.xlsx':
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            return [validate_phase(row) for row in book.active.iter_rows(min_row=2, max_col=8, values_only=True) if any(x is not None for x in row)]
        finally:
            book.close()
    rows = []
    for block in gemmi.cif.read_string(Path(path).read_text(encoding="utf-8-sig")):
        tags = ['length_a','length_b','length_c','angle_alpha','angle_beta','angle_gamma']
        values = [block.find_value('_cell_' + tag) for tag in tags]
        if not any(values):
            continue
        group = next((gemmi.cif.as_string(value) for tag in ('_space_group_name_H-M_alt','_symmetry_space_group_name_H-M','_space_group_IT_number','_symmetry_Int_Tables_number') if (value := block.find_value(tag)) and value not in ('.','?')), None)
        name = block.find_value('_chemical_name_common') or block.find_value('_chemical_formula_sum') or block.name
        rows.append(validate_phase((gemmi.cif.as_string(name), *(gemmi.cif.as_number(v) for v in values), group)))
    if not rows:
        raise ValueError('CIF 未包含晶胞参数')
    return rows

def image_from(data):
    with Image.open(io.BytesIO(data)) as source:
        if source.mode in ('I','F') or source.mode.startswith('I;16'):
            pixels = np.asarray(source, dtype=float)
            valid = pixels[np.isfinite(pixels)]
            if not len(valid):
                raise ValueError('TIFF 没有有效像素')
            lo, hi = np.percentile(valid, (1, 99.98))
            if hi <= lo:
                hi = valid.max()
            scaled = np.nan_to_num(np.clip((pixels-lo)*255/max(hi-lo,1e-12),0,255))
            return Image.fromarray(scaled.astype(np.uint8)).convert('RGB')
        return source.convert('RGB')

def peaks(image, fft_center=None):
    sample = image.convert('L')
    sample.thumbnail((1100,1100))
    raw = np.asarray(sample, dtype=np.float32)
    signal = gaussian_filter(raw, 0.9) - gaussian_filter(raw, 5)
    if fft_center is None:
        signal[int(raw.shape[0]*0.91):] = 0
    y,x = np.where((signal == maximum_filter(signal, 7)) & (signal > max(2.4, 0.026*signal.max())))
    brightness = gaussian_filter(raw, 2.2)
    dxx = gaussian_filter(raw, 1.7, order=(0,2))[y,x]
    dyy = gaussian_filter(raw, 1.7, order=(2,0))[y,x]
    dxy = gaussian_filter(raw, 1.7, order=(1,1))[y,x]
    curvature = (dxx+dyy+np.sqrt((dxx-dyy)**2+4*dxy**2))/2
    quality = np.maximum(-curvature,0)*9 + .14*brightness[y,x] + .10*signal[y,x]
    order = np.argsort(quality)[::-1][:220]
    points = []
    for q in order:
        iy, ix = y[q], x[q]
        window = np.maximum(signal[max(0,iy-2):iy+3,max(0,ix-2):ix+3],0)
        yy, xx = np.indices(window.shape)
        points.append(((max(0,ix-2)+(xx*window).sum()/window.sum())*image.width/sample.width,
                       (max(0,iy-2)+(yy*window).sum()/window.sum())*image.height/sample.height))
    if fft_center is not None:
        origin = np.asarray(fft_center)
        clearing = max(4,min(image.size)*.012)
        return np.asarray([origin,*[point for point in points if np.linalg.norm(origin-point)>clearing]])
    yy,xx = np.indices(raw.shape)
    central = ((xx-raw.shape[1]/2)**2+(yy-raw.shape[0]/2)**2) < (min(raw.shape)*.1)**2
    strong = np.where(central,brightness,0)
    cy,cx = np.unravel_index(strong.argmax(),strong.shape)
    if strong[cy,cx] > 35:
        origin = np.array([cx*image.width/sample.width,cy*image.height/sample.height])
        clearing = max(5,min(image.size)*.013)
        points = [origin,*[point for point in points if np.linalg.norm(origin-point)>clearing]]
    return np.asarray(points).reshape((-1,2))

async def _ocr(image):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    out = io.BytesIO()
    image.save(out, 'PNG')
    writer.write_bytes(out.getvalue())
    await writer.store_async()
    writer.detach_stream()
    stream.seek(0)
    bitmap = await (await BitmapDecoder.create_async(stream)).get_software_bitmap_async()
    engine = OcrEngine.try_create_from_language(Language('en-US')) or OcrEngine.try_create_from_user_profile_languages()
    return (await engine.recognize_async(bitmap)).text if engine else ''

def read_scale(image):
    import re
    thumbnail = image.convert('L')
    thumbnail.thumbnail((1400,1400))
    data = np.asarray(thumbnail)
    h,w = data.shape
    candidates = []
    for y in range(int(h*.74), h):
        edges = np.diff(np.r_[False, data[y] > 155, False].astype(int))
        for l,r in zip(np.where(edges == 1)[0],np.where(edges == -1)[0]):
            if w*.055 <= r-l <= w*.55:
                candidates.append((r-l, y, l,r))
    if not candidates:
        return None,None
    _, y, l, r = max(candidates)
    endpoints = [float(l*image.width/w),float(y*image.height/h),float((r-.65)*image.width/w),float(y*image.height/h)]
    crop = thumbnail.crop((max(0,l-20),max(0,y-int(h*.12)),min(w,r+35),y))
    crop = crop.resize((crop.width*3,crop.height*3))
    try:
        match = re.search(r'(\d+(?:[.,]\d+)?)\s*([nN][mM]|Å|A|Å)\s*(?:[-−–]\s*[1¹Iil]?|¹)\s*$', asyncio.run(_ocr(crop)).strip())
    except Exception:
        return endpoints,None
    if not match:
        return endpoints,None
    value = float(match[1].replace(',','.')) * (1 if match[2].lower() == 'nm' else 10)
    if value <= 0:
        return endpoints,None
    return endpoints,value

def scale_guess(image):
    endpoints,value=read_scale(image)
    return [*endpoints,value] if endpoints and value else None

def scale_from_pixels(length, value, endpoints=None):
    if not math.isfinite(length) or length<=0 or not math.isfinite(value) or value<=0:
        raise ValueError('像素长度和对应数值必须大于零。')
    if not endpoints:
        return [0,0,length,0,value]
    x,y,u,v=endpoints
    ratio=length/math.dist((x,y),(u,v))
    return [x,y,x+(u-x)*ratio,y+(v-y)*ratio,value]

def nm_per_pixel(scale):
    return scale[4] / math.dist(scale[:2], scale[2:4])

@lru_cache(maxsize=64)
def reflections(phase):
    _,a,b,c,alpha,beta,gamma,group = phase
    cell = gemmi.UnitCell(a,b,c,alpha,beta,gamma)
    ops = gemmi.find_spacegroup_by_name(str(group)).operations()
    hkls = np.array([(h,k,l) for h in range(-10,11) for k in range(-10,11) for l in range(-14,15)
                     if (h or k or l) and not ops.is_systematically_absent([h,k,l])])
    sequence = {'4H-SiC':'ABAC','6H-SiC':'ABCACB'}.get(phase[0])
    if sequence:
        # Ideal close-packed Si–C bilayers. Use the stacking contribution
        # to reject cancellations absent from the space-group tests alone.
        ab = {'A': (0,0), 'B': (1/3,2/3), 'C': (2/3,1/3)}
        layers = np.array([(*ab[layer],i/len(sequence)) for i,layer in enumerate(sequence)])
        stacking = np.abs(np.exp(2j*np.pi*(hkls @ layers.T)).sum(axis=1))
        hkls = hkls[stacking>1e-6]
    basis = np.asarray(cell.frac.mat).T
    reciprocal = hkls @ basis.T * 10
    lengths = np.linalg.norm(reciprocal, axis=1)
    return hkls, reciprocal, lengths

def recommended(points, image_size, excluded=()):
    if len(points)<4:
        return []
    size = min(image_size)
    tree = cKDTree(points)
    midpoint = np.array(image_size)/2
    best = []
    for rank, center in enumerate(points[:16]):
        if np.linalg.norm(center-midpoint)>size*.18:
            continue
        distance, partners = tree.query(2*center-points)
        lengths = np.linalg.norm(points-center,axis=1)
        support = (distance < max(3,size*.008)) & (lengths > size*.035)
        best.append((int(support.sum()) - np.linalg.norm(center-midpoint)/size*85 - rank*4,center,distance,partners,lengths))
    if not best:
        return []
    _,center,distance,partners,lengths = best[0] if np.linalg.norm(points[0]-midpoint)<size*.11 and len(best) and np.array_equal(best[0][1],points[0]) else max(best, key=lambda item:item[0])
    outside = [i for i in np.argsort(lengths) if lengths[i]>size*.045 and
               all(np.linalg.norm(points[i]-e)>size*.013 for e in excluded)]
    pool = list(dict.fromkeys(sorted(outside)[:20] + outside[:22]))
    triples = []
    for i in pool:
        if distance[i]>max(4,size*.015):
            continue
        a, opposite = points[i],points[partners[i]]
        origin = (a+opposite)/2
        for j in pool:
            b = points[j]
            cross = abs(np.linalg.det(np.stack((a-origin,b-origin))))
            if cross < lengths[i]*lengths[j]*.33:
                continue
            residual,_ = tree.query(a+b-origin)
            score = lengths[i]+lengths[j]+3*min(residual,size*.10) + 24*math.log1p(i/8+j/8)
            triples.append((score,np.stack((a,opposite,b))))
    return [item[1] for item in sorted(triples,key=lambda item:item[0])[:155]]

@lru_cache(maxsize=4096)
def equivalent_zone(group, zone):
    ops = gemmi.find_spacegroup_by_name(str(group)).operations().sym_ops
    values = [tuple(np.asarray(op.rot) @ zone // op.DEN) for op in ops]
    return min(values + [tuple(-x for x in row) for row in values])

def fit(points, triples, scale, phases, tolerance=None):
    if not len(points) or not len(triples) or not scale:
        return []
    factor = nm_per_pixel(scale)
    auto_px = max(2.6, math.dist(scale[:2],scale[2:4])*.037)
    ta,tb,angle = tolerance or (auto_px,auto_px,5)
    tree = cKDTree(points)
    nearest = max(2.6, auto_px)
    scores = {}
    weights = 1 / (1 + np.arange(len(points))/13)
    lower,upper=points.min(axis=0),points.max(axis=0)
    extent=float(max(upper-lower))
    for trip in triples:
        a,ap,b = np.asarray(trip)
        center = (a+ap)/2
        va,vb = a-center,b-center
        la,lb = np.linalg.norm(va),np.linalg.norm(vb)
        if la < 1 or lb < 1:
            continue
        cosine = np.clip(np.dot(va,vb)/la/lb,-1,1)
        measured = np.degrees(np.arccos(cosine))
        if measured < 12 or measured > 168:
            continue
        xy = np.stack((va,vb))
        for phase in phases:
            hkls, vectors, norms = reflections(tuple(phase))
            aa = np.where(abs(norms/factor-la) <= ta)[0]
            bb = np.where(abs(norms/factor-lb) <= tb)[0]
            if not len(aa) or not len(bb):
                continue
            cosines = (vectors[aa] @ vectors[bb].T) / norms[aa,None] / norms[bb]
            errors = abs(np.degrees(np.arccos(np.clip(cosines,-1,1)))-measured)
            i,j = np.where(errors<=angle)
            by_zone = {}
            for x,y in zip(i,j):
                h,k = hkls[aa[x]],hkls[bb[y]]
                zone = np.cross(h,k)
                divisor = np.gcd.reduce(abs(zone))
                if not divisor:
                    continue
                zone //= divisor
                if next(v for v in zone if v) < 0:
                    zone *= -1
                v,w = vectors[aa[x]],vectors[bb[y]]
                error_a = abs(norms[aa[x]]/factor-la)
                error_b = abs(norms[bb[y]]/factor-lb)
                error = error_a/ta + error_b/tb + errors[x,y]/angle
                key = equivalent_zone(phase[-1],tuple(zone))
                if key not in by_zone or by_zone[key][0] > error:
                    by_zone[key] = (error,h,k,zone,v,w,error_a,error_b,errors[x,y])
            for key,(error,h,k,zone,v,w,ea,eb,ec) in sorted(by_zone.items(),key=lambda item:item[1][0])[:10]:
                indices = (hkls @ zone == 0) & (norms/factor < extent*.84)
                plane = np.stack((v,w))


                expected_basis, _, _ = np.linalg.svd(plane.T, full_matrices=False)
                coords = vectors[indices] @ expected_basis / factor
                ref = plane @ expected_basis / factor
                u,_,vt = np.linalg.svd(ref.T @ xy)
                projected = center + coords @ (u @ vt)
                d,index = tree.query(projected)
                # When multiple theoretical reflections fall by the same local maximum,
                # retain only the closest correspondence for scoring and labeling.
                feasible=np.flatnonzero(d<nearest)
                ordered=feasible[np.argsort(d[feasible],kind='stable')]
                _,first=np.unique(index[ordered],return_index=True)
                found=np.sort(ordered[first])
                count=len(found)
                visible=np.all((projected>=lower-nearest) & (projected<=upper+nearest),axis=1)
                complexity=int(visible.sum())

                fourth = a+b-center
                fourth_distance,_ = tree.query(fourth)
                score = error + .55*np.median(d[found]) if count else error+3
                matched_weight = weights[np.unique(index[found])].sum()
                score += 1.5*min(2,fourth_distance/max(4,nearest)) - matched_weight*.68
                score += 1.8*max(0,complexity-count)/max(5,count)
                score += .2*max(0,sum(abs(zone))-4)
                score += np.linalg.norm(center-points[0])/max(15,extent*.1) if np.linalg.norm(points[0]-(upper+lower)/2)<extent*.14 else 0
                if phase[0] == 'B2' and np.all(np.sum(hkls[indices][found],axis=1)%2 == 0):
                    score += .8
                record = dict(phase=phase[0], space_group=phase[-1], zone=zone.tolist(), trip=np.asarray(trip).tolist(), h=h.tolist(), k=k.tolist(),
                              score=float(score), error=[float(ea),float(eb),float(ec)], fourth=bool(fourth_distance<nearest*1.5),
                              spots=[[points[n].tolist(), label.tolist()] for n,label in zip(index[found],hkls[indices][found])],
                              theoretical=projected[visible].tolist(),
                              residuals=[[projected[m].tolist(),points[index[m]].tolist()] for m in found],
                              measured=[float(1/(la*factor)),float(1/(lb*factor)),float(measured)],
                              theoretical_d=[float(1/np.linalg.norm(v)),float(1/np.linalg.norm(w)),
                                             float(np.degrees(np.arccos(np.clip(np.dot(v,w)/np.linalg.norm(v)/np.linalg.norm(w),-1,1))))],
                              hexagonal=math.isclose(phase[6],120,abs_tol=.2) and math.isclose(phase[1],phase[2],rel_tol=.002)
                                         and all(math.isclose(phase[i],90,abs_tol=.2) for i in (4,5)))
                ident = (phase[0],key)
                if ident not in scores or scores[ident]['score'] > score:
                    scores[ident] = record
    return sorted(scores.values(),key=lambda r:r['score'])[:20]

def analyze(image, scale, phases, tolerance, multi, on_scale=None, fft_center=None):
    if not scale:
        bar,value=read_scale(image)
        if on_scale and bar:
            on_scale(bar)
        scale=[*bar,value] if bar and value else None
    spots = peaks(image,fft_center)
    triples = recommended(spots,image.size)
    rounds = []
    candidates = fit(spots,triples,scale,phases,tolerance)
    if candidates:
        rounds.append(candidates)
    if candidates and multi:
        remaining = spots
        center = np.mean(candidates[0]['trip'][:2],axis=0)
        for _ in range(5):
            used = np.asarray([p for p,_ in rounds[-1][0]['spots']])
            if not len(used):
                break
            remaining = remaining[cKDTree(used).query(remaining)[0]>max(3,min(image.size)*.01)]
            remaining = remaining[np.linalg.norm(remaining-center,axis=1)>max(3,min(image.size)*.01)]
            if len(remaining)<7:
                break
            rest = np.vstack([center,remaining])
            options = fit(rest,recommended(rest,image.size),scale,phases,tolerance)
            if not options or len(options[0]['spots'])<7 or not options[0]['fourth']:
                break
            rounds.append(options)
    return scale, spots.tolist(), rounds, (triples[0].tolist() if len(triples) else None)










