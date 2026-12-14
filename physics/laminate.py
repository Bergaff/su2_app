"""Classical laminate theory. SI internally, engineering shear strains."""
import numpy as np

# NASA CompDam_DGD tests/IM7-8552-C3D.inp, b003b3e3. Moduli GPa, limits MPa.
IM7 = dict(E1=171.42, E2=9.08, G12=5.29, nu12=.32, Xt=2326.2, Xc=1200.1,
           Yt=62.3, Yc=199.8, S=92.3, density=1570.)


def laminate(angles, thickness, props):
    """Equal plies from negative to positive z, total thickness in m."""
    if isinstance(angles, str):
        angles = [float(a) for a in angles.replace('/', ' ').split()]
    if not 1 <= len(angles) <= 256 or not np.isfinite(angles).all() or thickness <= 0:
        raise ValueError("Введите от 1 до 256 углов слоёв в градусах.")
    if not all(np.isfinite(props[k]) and props[k] > 0 for k in IM7 if k != 'nu12'):
        raise ValueError("Проверьте модули, плотность и пределы слоя.")
    e, f, g = (props[k]*1e9 for k in ('E1', 'E2', 'G12'))
    nu = props['nu12']
    if not np.isfinite(nu) or nu*nu*f >= e:
        raise ValueError("Недопустимый коэффициент Пуассона слоя.")
    q = np.linalg.inv([[1/e, -nu/e, 0], [-nu/e, 1/f, 0], [0, 0, 1/g]])
    z = np.linspace(-thickness/2, thickness/2, len(angles)+1)
    a, b, d = np.zeros((3, 3, 3))
    local = []
    for i, angle in enumerate(angles):
        c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
        transform = np.array([[c*c, s*s, c*s], [s*s, c*c, -c*s],
                              [-2*c*s, 2*c*s, c*c-s*s]])
        qb = transform.T @ q @ transform
        lo, hi = z[i:i+2]
        a += qb*(hi-lo)
        b += qb*(hi**2-lo**2)/2
        d += qb*(hi**3-lo**3)/3
        for face in (lo, hi):
            local.append(q @ transform @ np.hstack((np.eye(3), face*np.eye(3))))
    abd = np.block([[a, b], [b, d]])
    compliance = np.linalg.inv(abd)
    return dict(ABD=abd, Ex=1/(compliance[0, 0]*thickness),
                Gxy=1/(compliance[2, 2]*thickness), angles=angles,
                stress=np.array(local) @ compliance[:, [0, 2]]*thickness,
                coupled=np.linalg.norm(b) > 1e-8*np.linalg.norm(a)*thickness)


def failure(stack, props, axial, shear, sf):
    """Local stresses at both faces from average axial/shear stresses (Pa).
    Tsai-Wu with assumed F12=-0.5 sqrt(F11 F22); report peak across faces.
    """
    stress = np.stack(np.broadcast_arrays(axial, shear), axis=-1)
    xt, xc, yt, yc, limit = (props[k] for k in ('Xt', 'Xc', 'Yt', 'Yc', 'S'))
    factors = []
    for matrix in stack['stress']:
        x, y, t = np.moveaxis((stress @ matrix.T)*(sf/1e6), -1, 0)
        linear = x*(1/xt-1/xc) + y*(1/yt-1/yc)
        quadratic = x*x/(xt*xc) + y*y/(yt*yc) - x*y/np.sqrt(xt*xc*yt*yc) + (t/limit)**2
        factors.append(linear + quadratic)
    return np.array(factors)
