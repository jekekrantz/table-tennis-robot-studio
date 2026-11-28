"""Joint offline calibration of fixed-camera ball flight, launch commands and table contact."""
import argparse
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, minimize
from scipy.sparse import lil_matrix
from scipy.spatial.transform import Rotation

from tools.fit_joint_impact_trajectories import STATE_SCALE, ShotFit, incoming_matches, rms
from tools.fit_observed_impact_trajectories import xyz
from tools.fit_physics_ball_trajectory import camera_basis
from tools.fit_robot_to_fixed_trajectories import COMMANDS, DEFAULT, LABELS, vector
from tools.fit_shared_table_rebound import associate
from tools.refine_incoming_ball_images import Flight, path_points, read, write


SHARED_SCALE = np.array([.06,.06,.05,4.,.12,.45,.15,2.,.15,.25,5.,
                         .035,.08,.025,.025,.04,.15,.15])
SHARED_LO = np.array([-.30,-.3,-.15,-20,.5,-2,.5,-8,.5,.25,-15,
                      -.20,.04,-.10,-.10,-.85,.6,.6])
SHARED_HI = np.array([.30,.3,.15,20,1.5,2,1.5,8,1.5,2.,15,
                      .12,.60,.10,.10,-.15,1.4,1.4])


GEOMETRY_NAMES = ('BASE_BACK_TO_YAW_PIVOT_M','YAW_PIVOT_HEIGHT_M',
                  'YAW_TO_PITCH_PIVOT_M','PITCH_PIVOT_TO_WHEELS_M')
GEOMETRY_SIGMA = np.array([.025,.020,.025,.025])
ANGLE_SIGMA = np.array([2.,2.])  # elevation, aim in degrees


def quadratic_prior(residual):
    # Compensate for least_squares' soft_l1 loss with f_scale=2.
    return residual*np.sqrt(1+(residual/4)**2)


def geometry_options(shared):
    return dict(zip(GEOMETRY_NAMES,shared[18:].tolist())) if len(shared)>18 else None


def normal(shared):
    n = np.r_[shared[13:15],1.]
    return n/np.linalg.norm(n)


def bounce_options(shared):
    return dict(restitutionOffset=float(shared[11]), friction=float(shared[12]),
                normal=normal(shared).tolist())


def joint_sparsity(block_sizes, shared_size, local_size, shared_residuals):
    """Build the common per-shot block pattern for sparse finite differences."""
    pattern=lil_matrix((sum(block_sizes)+shared_residuals,shared_size+len(block_sizes)*local_size),dtype=bool)
    start=0
    for i,count in enumerate(block_sizes):
        pattern[start:start+count,:shared_size]=True
        pattern[start:start+count,shared_size+i*local_size:shared_size+(i+1)*local_size]=True
        start+=count
    pattern[start:,:shared_size]=True
    return pattern.tocsr()


def solve_joint_stage(residual,x,low,high,sparsity,budget,tolerance,**solver_options):
    initial=residual(x)
    fit=least_squares(residual,x,bounds=(low,high),jac_sparsity=sparsity,
                      loss='soft_l1',f_scale=2,x_scale='jac',max_nfev=budget,
                      ftol=tolerance,xtol=1e-8,gtol=1e-8,**solver_options)
    projected_gradient=float(np.linalg.norm(fit.x-np.clip(fit.x-fit.grad,low,high),ord=np.inf))
    report=dict(initialCost=float(np.sum(4*(np.hypot(1,initial/2)-1))),
                cost=float(fit.cost),evaluations=fit.nfev,jacobianEvaluations=fit.njev,status=fit.status,
                termination=fit.message,optimality=float(fit.optimality),projectedGradientInf=projected_gradient)
    return fit,report


def launch_whitening(cases, states, shared, modeled_launches):
    residuals=np.array([case.residual(state,shared,launch,command_only=True)
                        for case,state,launch in zip(cases,states,modeled_launches)])
    covariances=[]
    for block in residuals.transpose(1,0,2):
        center=np.median(block,axis=0)
        scale_mad=np.maximum(.25,1.4826*np.median(abs(block-center),axis=0))
        covariance=np.cov(np.clip(block-center,-4*scale_mad,4*scale_mad),rowvar=False)
        covariances.append(.8*covariance+.2*np.diag(np.diag(covariance)))
    variance,axes=np.linalg.eigh(np.asarray(covariances))
    return axes,np.sqrt(np.maximum(variance,0)),covariances


def visual_command_weight(command_rms,visual_rms):
    excess=max(0.,command_rms-max(visual_rms+.45,1.4*visual_rms))
    return max(.02,1/(1+(excess/.4)**3))


class CoupledShot(ShotFit):
    def __init__(self, flight, baseline, incoming, outgoing, command, fire):
        super().__init__(flight, baseline, incoming, outgoing)
        self.command = command
        self.fire = fire
        self.audio_cue = None
        self.launch_position_sigma_m = .05
        self.quadratic_release_prior = False
        self.contact_sigma_m = .012
        self.quadratic_contact_prior = False
        self.near_impact_sigma_px = 1.5
        self.rigid_contact = False
        first = self.times[0].min()
        self.launch_anchor = min(first-.001,fire+.03)
        self.state = np.r_[self.state,0.]
        self.low = np.r_[self.low,-4.]
        self.high = np.r_[self.high,min(4.,(first-self.launch_anchor)/.035)]
        self.indices = [[np.flatnonzero(mask)[::1 if i else -1]
                         for i,mask in enumerate(self.check if held else [~c for c in self.check])]
                        for held in (False,True)]

    def enable_actuator_fit(self):
        self.state=np.r_[self.state,0.,0.]
        self.low=np.r_[self.low,-4.,-4.]
        self.high=np.r_[self.high,4.,4.]

    def fitted_launch_time(self, state):
        return self.launch_anchor+.035*state[10]

    def physics(self, shared):
        self.flight.calibration['physics'].update(dragScale=float(shared[16]),magnusScale=float(shared[17]))

    def impact_parameters(self,state,shared):
        parameters=self.activate(state[:10])
        if self.rigid_contact:
            n=normal(shared)
            denominator=n@self.flight.ray
            height=shared[15]+self.flight.diameter/2-n@self.flight.ray_origin
            depth=height/denominator if abs(denominator)>1e-8 else -1.
            if depth<=0:
                raise ValueError('Bounce ray must intersect the ball-center plane in front of the camera')
            parameters[0]=depth
        return parameters

    def residual(self, state, shared, launch=None, held=False, position_weight=1., motion_weight=1.,
                 command_whiteners=None, command_only=False):
        self.physics(shared)
        parameters = self.impact_parameters(state,shared)
        f = self.flight
        differences = []
        for segment, ids in enumerate(self.indices[held]):
            timeline = self.times[segment][ids].tolist()
            if segment==0 and launch is not None:
                timeline.append(self.fitted_launch_time(state))
            samples = f.request(parameters,timeline,rebound=bool(segment),
                                table_bounce=bounce_options(shared),states=(segment==0 and launch is not None))
            if segment==0 and launch is not None:
                release=samples[-1]
                samples=np.array([vector(s['position']) for s in samples[:-1]])
            differences.append(f.project(samples)[:,:2]-self.pixels[segment][ids])
        if launch is None:
            return differences
        center = f.point_at_depth(parameters[0])
        position,velocity,spin = launch(state) if callable(launch) else launch
        cue = self.audio_cue
        timing = [] if cue is None else [(f.impact_time + np.linalg.norm(center)/cue['assumedSoundSpeedMps']
             - cue['association']['arrivalVideoTimeSeconds'])/cue['timingSigmaSeconds']]
        command_errors=np.array([(vector(release['position'])-position)/self.launch_position_sigma_m,
                                 (vector(release['velocity'])-velocity)/.55,
                                 (parameters[4:]-spin)/14])
        if command_only:
            return command_errors
        if command_whiteners is not None:
            command_errors=np.einsum('kij,kj->ki',command_whiteners,command_errors)
        release_error=command_errors[0]
        release_error=position_weight*release_error
        if self.quadratic_release_prior:
            release_error=quadratic_prior(release_error)
        contact_error=[] if self.rigid_contact else [(normal(shared)@center-shared[15]-f.diameter/2)/self.contact_sigma_m]
        if self.quadratic_contact_prior and contact_error:
            contact_error=quadratic_prior(np.asarray(contact_error))
        image_terms = []
        for e, times, ids in zip(differences,self.times,self.indices[held]):
            # Freeze the variance window at the visual seed so the optimizer
            # cannot shift the fitted bounce to downweight a difficult frame.
            fraction = np.clip(1-abs(times[ids]-self.anchor[0])/.016,0,1)
            sigma = 1.5+(self.near_impact_sigma_px-1.5)*fraction
            image_terms.append((e/sigma[:,None]).ravel()*np.sqrt(18/len(e)))
        return np.r_[*image_terms, timing,
                     contact_error,
                     release_error,
                     motion_weight*command_errors[1],
                     motion_weight*command_errors[2],
                     state[:10]*.55,state[10]*.7,state[11:]]

    def export_solution(self, shared, metrics):
        self.physics(shared)
        parameters=self.impact_parameters(self.state,shared)
        f=self.flight
        t=dict(seconds=float(f.impact_time),frame=None)
        before=[row for row,_ in self.measurements[0]]
        after=[row for row,_ in self.measurements[1]]
        incoming=path_points(f,parameters,[t,*reversed(before)])[::-1]
        outgoing=path_points(f,parameters,[t,*after],rebound=True,table_bounce=bounce_options(shared),
                             plane_normal=normal(shared))
        result=dict(kind='Joint robot and table fit',path=incoming,bounceSeconds=t['seconds'],
                    bounceImagePx=f.impact_pixel.tolist(),spinRps=parameters[4:].tolist(),
                    rebound=dict(path=outgoing,incomingExtension=[],jointlyFitted=True),jointFit=metrics)
        if self.quadratic_release_prior:
            result['fittedLaunchVideoSeconds']=float(self.fitted_launch_time(self.state))
        if len(self.state)>11:
            angles=corrected_commands([self],shared,[self.state])[0]
            result['robotActuatorState']=dict(elevationDeg=float(angles[2]),aimDeg=float(angles[3]),
                elevationOffsetDeg=float(self.state[11]*ANGLE_SIGMA[0]),
                aimOffsetDeg=float(self.state[12]*ANGLE_SIGMA[1]))
        return result


def table_transform(shared, rotation, camera):
    # Retain the calibrated table axes as the in-plane gauge. Rotate their
    # normal onto the new plane and move the table origin along that normal.
    original=rotation[:,2]
    n=normal(shared)
    cross=np.cross(original,n)
    angle=np.arctan2(np.linalg.norm(cross),np.dot(original,n))
    align=Rotation.from_rotvec(cross*angle/max(np.linalg.norm(cross),1e-12)).as_matrix()
    mapped=align@rotation
    origin=-rotation@camera
    origin=origin+(shared[15]-n@origin)*n
    return mapped,origin


def corrected_commands(cases, shared, states=None):
    _,_,_,_,sg,sb,eg,eb,ag,wg,wb=shared[:11]
    commands=np.array([case.command for case in cases])
    corrected=commands*[sg,wg,eg,ag]+[sb,wb,eb,0.]
    if states is not None:
        for row,state in zip(corrected,states):
            if len(state)>11:
                row[2:]+=state[11:]*ANGLE_SIGMA
    return corrected


def launches(bridge, cases, shared, rotation, camera, states=None):
    x,y,z,yaw=shared[:4]
    corrected=corrected_commands(cases,shared,states)
    answer=bridge.request(dict(type='robotLaunchStates',robotPose=dict(x=x,y=y,z=z,yawDeg=yaw),
        geometry=geometry_options(shared),shots=[dict(zip(COMMANDS,row)) for row in corrected]))['states']
    mapped,origin=table_transform(shared,rotation,camera)
    return [(mapped@vector(s['position'])+origin,
             mapped@vector(s['velocity']),mapped@vector(s['omega'])/(2*np.pi)) for s in answer]


def shot_contact_fit(output, cases, shared, robot, launch_for=None, command_checks=None):
    """Hold common calibration fixed and compare two per-shot state fits."""
    contact_indices = np.array([11,12])
    prior = shared[contact_indices]
    sigma = SHARED_SCALE[contact_indices]
    low = (SHARED_LO[contact_indices]-prior)/sigma
    high = (SHARED_HI[contact_indices]-prior)/sigma
    table_normal = normal(shared)
    results = {}
    for (name,case),launch in zip(cases.items(),robot):
        if launch_for:
            launch=launch_for(case,shared)
        check={k:v for k,v in (command_checks or {}).get(name,{}).items()
               if k in ('commandWeight','commandTrainRmsPx','visualTrainRmsPx')}
        weight=check.get('commandWeight',1.)
        def shared_residual(state):
            return case.residual(state,shared,launch,position_weight=weight,motion_weight=weight)

        control = least_squares(shared_residual,case.state,bounds=(case.low,case.high),
                                loss='soft_l1',f_scale=2,max_nfev=40).x
        before = rms(case.residual(control,shared,held=True))

        def settings_for(offset):
            local = shared.copy()
            local[contact_indices] = prior+offset*sigma
            return local

        def per_shot_residual(q):
            return np.r_[case.residual(q[:-2],settings_for(q[-2:]),launch,
                                      position_weight=weight,motion_weight=weight),q[-2:]]

        fit = least_squares(per_shot_residual,np.r_[control,0.,0.],
                            bounds=(np.r_[case.low,low],np.r_[case.high,high]),
                            loss='soft_l1',f_scale=2,max_nfev=40)
        local = settings_for(fit.x[-2:])
        case.state = fit.x[:-2]
        after = rms(case.residual(case.state,local,held=True))
        shift=(case.state[:10]-control[:10])*STATE_SCALE
        metrics=dict(heldOutRmsBeforePx=before,heldOutRmsAfterPx=after,
                     contactShiftPx=float(np.linalg.norm(shift[1:3])),contactShiftMs=float(shift[0]*1000),
                     incomingFrames=len(case.times[0]),postFrames=len(case.times[1]))
        result = case.export_solution(local,metrics)
        metrics.update(check)
        incoming_velocity=np.dot(result['path'][-1]['velocityMps'],table_normal)
        outgoing_velocity=np.dot(result['rebound']['path'][0]['velocityMps'],table_normal)
        baseline_incoming=(case.anchor[4:7]+STATE_SCALE[4:7]*control[4:7])@table_normal
        metrics.update(restitutionOffset=float(local[11]),friction=float(local[12]),
                       normalSpeedRatio=float(-outgoing_velocity/incoming_velocity),
                       effectiveRestitution=float(np.clip(.98+.02*incoming_velocity+local[11],0,1)),
                       sharedEffectiveRestitution=float(np.clip(.98+.02*baseline_incoming+shared[11],0,1)))
        result['kind']='Per-shot bounce fit'
        result['rebound']['contactParameters']=bounce_options(local)
        write(output/f'{name}.json',result)
        results[name]=metrics
    write(output/'summary.json',dict(shared=bounce_options(shared),
          regularization=dict(restitutionOffsetSigma=float(sigma[0]),frictionSigma=float(sigma[1])),
          shots=results))
    print('Compared shared and per-shot contact refits for',len(results),'shots',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--per-shot-contact',action='store_true')
    parser.add_argument('--visual-endpoints',action='store_true',
                        help='Use independent visual seeds and nominal calibration priors')
    parser.add_argument('--with-audio-cue',action='store_true',
                        help='Add the saved audio cue to the visual-endpoint fit for comparison')
    parser.add_argument('--connector-at-edge',action='store_true',
                        help='Pin the projected rear power connector to the robot-side short edge midpoint')
    parser.add_argument('--connector-local-xy-m',nargs=2,type=float,default=None,
                        metavar=('X','Y'),help='Measured connector offset from the rear-base origin')
    parser.add_argument('--tight-wheel-release',action='store_true',
                        help='Use a quadratic 2 mm position prior at the wheel exit')
    parser.add_argument('--fit-launch-geometry',action='store_true',
                        help='Fit pivot dimensions and per-shot aim/elevation with a 1 mm release prior')
    parser.add_argument('--quadratic-contact-mm',type=float,
                        help='Quadratic prior on the radius-corrected tabletop gap, in mm')
    parser.add_argument('--near-impact-sigma-px',type=float,default=1.5,
                        help='Center uncertainty at the visual bounce seed; tapers to 1.5 px at 16 ms')
    parser.add_argument('--contact-continuation',action='store_true',
                        help='Run four passes at 2 mm before tightening the contact prior below 2 mm')
    parser.add_argument('--diagnose-launch',action='store_true',
                        help='Use the saved shared fit and ablate the release priors with fixed calibration')
    parser.add_argument('--robust-commands',action='store_true',
                        help='Downweight launch constraints when they disagree with the image fit')
    parser.add_argument('--rigid-joint-start',type=int,choices=[-2,-1,0,1,2],
                        help='Refine the saved robust fit jointly with exact contact, optionally perturbing the start')
    parser.add_argument('--anchor-wheel-link',action='store_true',
                        help='Hold pitch pivot to wheels at its nominal measured length')
    parser.add_argument('--image-only-shot',help='Refit a shot against the saved rigid table using image detections alone')
    parser.add_argument('--wide-joint',action='store_true',
                        help='Recover high-error local starts using bounded visual search before joint refinement')
    parser.add_argument('--blend-magnus-breakpoints',action='store_true',
                        help='Test a continuous Magnus interpolation within 4 rad/s of each breakpoint')
    parser.add_argument('--joint-noise-continuation',action='store_true',
                        help='Taper the launch uncertainties from 4 times nominal to their target during the joint solve')
    parser.add_argument('--joint-residual-covariance',action='store_true',
                        help='Initialize the joint noise continuation from training launch residual covariances')
    parser.add_argument('--joint-max-evaluations',type=int,default=80,
                        help='Evaluation limit for a joint solve with fixed uncertainties')
    parser.add_argument('--resume-joint-evaluations',type=int,
                        help='Continue a saved covariance fit at target noise for up to this many additional evaluations')
    args=parser.parse_args()
    if args.quadratic_contact_mm is not None and (
            not np.isfinite(args.quadratic_contact_mm) or args.quadratic_contact_mm <= 0):
        parser.error('--quadratic-contact-mm must be finite and positive')
    if not np.isfinite(args.near_impact_sigma_px) or args.near_impact_sigma_px < 1.5:
        parser.error('--near-impact-sigma-px must be finite and at least 1.5')
    if args.contact_continuation and not (args.quadratic_contact_mm is not None and args.quadratic_contact_mm < 2):
        parser.error('--contact-continuation requires --quadratic-contact-mm below 2')
    if args.fit_launch_geometry:
        args.tight_wheel_release=True
    if args.tight_wheel_release and not args.connector_at_edge:
        parser.error('--tight-wheel-release requires --connector-at-edge')
    root=args.dataset
    if args.with_audio_cue and not args.visual_endpoints:
        parser.error('--with-audio-cue requires --visual-endpoints')
    work=root
    if args.visual_endpoints:
        work=root/'visual-endpoint-fit-720p240'/('with-audio-cue' if args.with_audio_cue else 'images-only')
    if args.connector_local_xy_m is not None and not args.connector_at_edge:
        parser.error('--connector-local-xy-m requires --connector-at-edge')
    if args.connector_at_edge:
        work=work/'connector-at-edge'
    if args.tight_wheel_release:
        work=work/'tight-wheel-release'
    if args.fit_launch_geometry:
        work=work/'fitted-geometry'
    if args.quadratic_contact_mm is not None:
        work=work/f'quadratic-contact-{args.quadratic_contact_mm:g}mm'
    if args.contact_continuation:
        work=work/'continuation'
    if args.near_impact_sigma_px != 1.5:
        work=work/f'near-impact-{args.near_impact_sigma_px:g}px'
    if args.robust_commands:
        work=work/'robust-commands'
    checkpoint=work/'joint-robot-table-720p240'
    if args.rigid_joint_start is not None:
        if not args.robust_commands or not args.fit_launch_geometry or args.per_shot_contact or args.diagnose_launch:
            parser.error('--rigid-joint-start requires the shared robust fitted-geometry run')
        work=work/f'rigid-joint-{args.rigid_joint_start:+d}'
        if args.anchor_wheel_link:
            work=work/'anchored-wheel-link'
    elif args.anchor_wheel_link:
        parser.error('--anchor-wheel-link requires --rigid-joint-start')
    if args.image_only_shot and args.rigid_joint_start is None:
        parser.error('--image-only-shot requires --rigid-joint-start')
    if args.wide_joint:
        if args.rigid_joint_start is None or args.image_only_shot:
            parser.error('--wide-joint requires a rigid joint run without --image-only-shot')
        work=work/'wide-start'
    if args.blend_magnus_breakpoints:
        if not args.wide_joint:
            parser.error('--blend-magnus-breakpoints requires --wide-joint')
        work=work/'smooth-magnus'
    if args.joint_noise_continuation:
        if not args.wide_joint:
            parser.error('--joint-noise-continuation requires --wide-joint')
        work=work/'noise-continuation'
    if args.joint_residual_covariance:
        if not args.joint_noise_continuation:
            parser.error('--joint-residual-covariance requires --joint-noise-continuation')
        work=work/'residual-covariance'
    if args.joint_max_evaluations!=80:
        if args.rigid_joint_start is None or args.joint_noise_continuation or args.joint_max_evaluations<1:
            parser.error('--joint-max-evaluations requires a positive budget for a fixed-noise joint run')
        work=work/f'evaluations-{args.joint_max_evaluations}'
    if args.resume_joint_evaluations is not None:
        if not args.joint_residual_covariance or args.resume_joint_evaluations<1:
            parser.error('--resume-joint-evaluations requires a saved covariance fit and a positive budget')
        checkpoint=work/'joint-robot-table-720p240'
        work=work/f'refine-{args.resume_joint_evaluations}'
    connector=np.array(args.connector_local_xy_m or [0.,0.])
    placement=None if not args.connector_at_edge else dict(
        reference='Rear power connector projection',tablePointM=[0.,0.,0.],
        connectorLocalXYM=connector.tolist(),usesRearBaseMidpointProxy=args.connector_local_xy_m is None,
        baseSupport='table surface',orientationFit='yaw only; pitch and roll follow table plane')
    scale,lower,upper=SHARED_SCALE,SHARED_LO,SHARED_HI
    if args.fit_launch_geometry:
        scale=np.r_[scale,2*GEOMETRY_SIGMA]
        lower=np.r_[lower,.12,.14,.015,.015]
        upper=np.r_[upper,.36,.34,.16,.16]
    active=np.arange(3 if placement else 0,len(scale))
    if args.anchor_wheel_link:
        active=active[active!=21]

    def enforce_placement(q):
        if placement:
            a=np.deg2rad(q[3])
            c,s=np.cos(a),np.sin(a)
            q[:2]=-np.array([[c,-s],[s,c]])@connector
            q[2]=0.
        return q

    output=work/('per-shot-bounce-720p240' if args.per_shot_contact else 'joint-robot-table-720p240')
    output.mkdir(parents=True,exist_ok=True)
    source=(root/'visual-endpoint-fit-720p240/extended' if args.visual_endpoints
            else root/'extended-rebound-720p240')
    inspector=root/'ball-detection-paired-shadow-720p240'
    camera=read(root/'recalibration/camera-720p240.json')['camera']
    camera_position,forward,right,up=camera_basis(camera['pose'])
    gravity=read(root/'recalibration/fit/report.json')['gravityPrior']['tableUpCamera']
    calibration=read(root/'shot-plan.json')['calibration']
    config={key:calibration[key] for key in ('physics','gravity')}
    if args.blend_magnus_breakpoints:
        config['physics']['magnusBreakpointBlendRadPerSec']=4.
    if args.visual_endpoints:
        corrections=dict(zip(LABELS,DEFAULT))
        initial_bounce=dict(restitutionOffset=0.,friction=.25)
    else:
        corrections=read(root/'robot-fit-fixed-trajectories.json')['nearNominalBase']['parameters']
        initial_bounce=read(root/'joint-impact-trajectories-720p240/summary.json')['parameters']
    bridge=None
    cases={}
    try:
        for shot in read(inspector/'candidates.json'):
            name=shot['shot']
            original=read(source/f'{name}.json')
            flight=Flight(camera,gravity,config,{**original,'rebound':{
                'incomingExtension':[original['path'][-1]]}},bridge=bridge)
            bridge=flight.bridge
            incoming=incoming_matches(shot,original)
            # Keep linked original detections together with the accepted
            # extended detections at their measured centers.
            outgoing=associate(shot,flight)
            extension=read(source/name/'attempts.json')
            by_frame={row['frame']:(row,p) for row,p in outgoing}
            by_frame.update({row['frame']:(row,np.array([row['candidate'][k] for k in ('x','y')]))
                             for row in extension if row['status']=='recovered'})
            initial_out=original['rebound']['path'][-1]['seconds']
            outgoing=[(row,p) for row,p in sorted(by_frame.values(),key=lambda item:item[0]['seconds'])
                      if flight.impact_time+.004 < row['seconds'] <= initial_out+1e-8]
            if len(incoming)<12 or len(outgoing)<5:
                continue
            params=read(root/'tracking-720p240'/name/'manifest.json')['shot']['params']
            cases[name]=CoupledShot(flight,original,incoming,outgoing,[params[k] for k in COMMANDS],shot['fire'])
            cases[name].near_impact_sigma_px=args.near_impact_sigma_px
            if args.quadratic_contact_mm is not None:
                cases[name].contact_sigma_m=args.quadratic_contact_mm/1000
                cases[name].quadratic_contact_prior=True
            if args.tight_wheel_release:
                cases[name].launch_position_sigma_m=.001 if args.fit_launch_geometry else .002
                cases[name].quadratic_release_prior=True
            if args.fit_launch_geometry:
                cases[name].enable_actuator_fit()
            if args.with_audio_cue:
                path=root/'tracking-720p240'/name/'physics-fit-audio/physics-fit.json'
                cases[name].audio_cue=read(path)['audioBounceConstraint']
        if not cases:
            raise ValueError('No usable two-sided tracks')
        rotation=next(iter(cases.values())).flight.basis.T@np.stack([right,-up,forward])
        contact_z=np.array([case.flight.initial[0]*case.flight.ray[2] for case in cases.values()])
        surface=np.median(contact_z)-calibration['physics']['ballDiameterM']/2
        seed=np.r_[[corrections[k] for k in LABELS],initial_bounce['restitutionOffset'],initial_bounce['friction'],
                   0.,0.,surface,calibration['physics']['dragScale'],calibration['physics']['magnusScale']]
        nominal=None
        if args.fit_launch_geometry:
            nominal=bridge.request(dict(type='robotGeometry'))['geometry']
            seed=np.r_[seed,[nominal[key] for key in GEOMETRY_NAMES]]
        seed=enforce_placement(seed)
        shared=seed.copy()
        names=list(cases)
        training=[name for name in names if int(name[-2:])%4]
        train=[cases[n] for n in training]
        all_cases=list(cases.values())
        def launch_for(case, q):
            return lambda state: launches(bridge,[case],q,rotation,camera_position,[state])[0]

        if args.per_shot_contact or args.diagnose_launch:
            saved=work/'joint-robot-table-720p240'
            prior_report=read(saved/'summary.json')
            table=prior_report['table']
            bounce=prior_report['bounce']
            n=np.asarray(table['normalCameraGravity'])
            shared=np.r_[[prior_report['robot'][k] for k in LABELS],
                         bounce['restitutionOffset'],bounce['friction'],n[:2]/n[2],
                         table['surfaceOffsetM'],prior_report['physics']['dragScale'],
                         prior_report['physics']['magnusScale']]
            if args.fit_launch_geometry:
                shared=np.r_[shared,[prior_report['robotGeometry'][key] for key in GEOMETRY_NAMES]]
            if args.diagnose_launch:
                report={}
                for name,case in cases.items():
                    saved_shot=read(saved/f'{name}.json')
                    impact=saved_shot['path'][-1]
                    depth=(case.flight.basis@impact['positionM'])[2]
                    launch_time=saved_shot.get('fittedLaunchVideoSeconds',case.launch_anchor)
                    values=np.r_[impact['seconds'],saved_shot['bounceImagePx'],depth,
                                 impact['velocityMps'],saved_shot['spinRps']]
                    initial=np.r_[(values-case.anchor)/STATE_SCALE,(launch_time-case.launch_anchor)/.035]
                    if len(case.state)>11:
                        angles=saved_shot['robotActuatorState']
                        initial=np.r_[initial,np.array([angles['elevationOffsetDeg'],angles['aimOffsetDeg']])/ANGLE_SIGMA]
                    initial=np.clip(initial,case.low,case.high)
                    launch=launch_for(case,shared)
                    report[name]={}
                    for tag,p,m in [('no-release',0,0),('all',1,1),('position-only',1,0),('motion-only',0,1)]:
                        def optimize(start):
                            return least_squares(
                                lambda s:case.residual(s,shared,launch,position_weight=p,motion_weight=m),
                                start,bounds=(case.low,case.high),loss='soft_l1',f_scale=2,max_nfev=65)
                        fit=optimize(initial)
                        if tag=='no-release':
                            visual_start=fit.x
                        elif tag=='all':
                            fit=min(fit,optimize(visual_start),key=lambda result:result.cost)
                        errors=case.residual(fit.x,shared,held=True)
                        params=case.activate(fit.x[:10])
                        f=case.flight
                        target,velocity,spin=launch(fit.x)
                        upper=case.times[0].min()
                        times=np.linspace(upper,min(upper,case.fire-.02),101)
                        states=f.request(params,times,states=True)
                        positions=np.array([vector(row['position']) for row in states])
                        nearest=np.argmin(np.linalg.norm(positions-target,axis=1))
                        release_delta=positions[nearest]-target
                        velocity_delta=vector(states[nearest]['velocity'])-velocity
                        report[name][tag]=dict(heldOutRmsPx=rms(errors),
                            bounceGapMm=float(1000*(normal(shared)@(params[0]*f.ray)-shared[15]-f.diameter/2)),
                            releaseDeltaMm=(1000*release_delta).tolist(),
                            releaseVelocityDeltaMps=velocity_delta.tolist(),
                            releaseSpinDeltaRps=(params[4:]-spin).tolist(),
                            actuatorOffsetDeg=(fit.x[11:]*ANGLE_SIGMA).tolist(), evaluations=fit.nfev)
                    contact_indices=np.array([11,12])
                    contact_scale=SHARED_SCALE[contact_indices]
                    def with_bounce(offset):
                        q=shared.copy()
                        q[contact_indices]+=offset*contact_scale
                        return q
                    def variable_bounce(state):
                        return np.r_[case.residual(state[:-2],with_bounce(state[-2:]),launch,
                                                  position_weight=0,motion_weight=0),state[-2:]]
                    low=(SHARED_LO[contact_indices]-shared[contact_indices])/contact_scale
                    high=(SHARED_HI[contact_indices]-shared[contact_indices])/contact_scale
                    bounce_fit=least_squares(variable_bounce,np.r_[visual_start,0.,0.],
                        bounds=(np.r_[case.low,low],np.r_[case.high,high]),loss='soft_l1',f_scale=2,max_nfev=65)
                    bounce_shared=with_bounce(bounce_fit.x[-2:])
                    report[name]['no-release-per-shot-bounce']=dict(
                        heldOutRmsPx=rms(case.residual(bounce_fit.x[:-2],bounce_shared,held=True)),
                        restitutionOffset=float(bounce_shared[11]),friction=float(bounce_shared[12]))
                    print(name,flush=True)
                write(work/'launch-ablation.json',report)
                return
            shot_contact_fit(output,cases,shared,launches(bridge,all_cases,shared,rotation,camera_position),
                             launch_for if args.fit_launch_geometry else None,
                             prior_report['shots'] if args.robust_commands else None)
            return
        baseline={}
        start_bounce=seed.copy()
        for n,case in cases.items():
            baseline[n]=rms(case.residual(np.zeros_like(case.state),start_bounce,held=True))

        command_checks={}

        def shot_residual(case,state,q,launch,noise_scale=1.,command_whiteners=None):
            weight=command_checks.get(case,{}).get('commandWeight',1.)/noise_scale
            return case.residual(state,q,launch,position_weight=weight,motion_weight=weight,
                                 command_whiteners=command_whiteners)

        def check_commands():
            for case in all_cases:
                launch=launch_for(case,shared)
                def solve(start,weight):
                    return least_squares(
                        lambda s:case.residual(s,shared,launch,position_weight=weight,motion_weight=weight),
                        start,bounds=(case.low,case.high),loss='soft_l1',f_scale=2,max_nfev=45)
                def image_rms(state):
                    return float(np.mean(rms(case.residual(state,shared))))
                visual=solve(case.state,0.)
                command=min(solve(case.state,1.),solve(visual.x,1.),key=lambda f:f.cost)
                before,after=image_rms(command.x),image_rms(visual.x)
                # Require an absolute and relative improvement on fitting
                # frames. Held-out frames are used only for evaluation.
                weight=visual_command_weight(before,after)
                command_checks[case]=dict(commandWeight=weight,commandTrainRmsPx=before,
                                          visualTrainRmsPx=after)
                case.state=command.x if weight==1. else solve(visual.x,weight).x

        def local_update(selected=None):
            selected=all_cases if selected is None else selected
            robot=launches(bridge,selected,shared,rotation,camera_position)
            for case,launch in zip(selected,robot):
                if args.fit_launch_geometry:
                    launch=launch_for(case,shared)
                def residual(state):
                    return shot_residual(case,state,shared,launch)
                case.state=least_squares(residual,case.state,bounds=(case.low,case.high),
                    loss='soft_l1',f_scale=2,max_nfev=20).x

        def from_active(scaled):
            q=seed.copy()
            q[active]+=scale[active]*scaled
            return enforce_placement(q)

        def shared_residual(scaled):
            q=from_active(scaled)
            robot=launches(bridge,train,q,rotation,camera_position,[case.state for case in train])
            return np.r_[np.concatenate([shot_residual(case,case.state,q,launch) for case,launch in zip(train,robot)]),
                         scaled*2]

        joint_status=None
        if args.rigid_joint_start is not None:
            resume=args.resume_joint_evaluations is not None
            if args.image_only_shot:
                checkpoint=output
            saved=read(checkpoint/'summary.json')
            n=np.array(saved['table']['normalCameraGravity'])
            shared=np.r_[[saved['robot'][k] for k in LABELS],saved['bounce']['restitutionOffset'],
                         saved['bounce']['friction'],n[:2]/n[2],saved['table']['surfaceOffsetM'],
                         saved['physics']['dragScale'],saved['physics']['magnusScale'],
                         [saved['robotGeometry'][k] for k in GEOMETRY_NAMES]]
            if args.anchor_wheel_link and not (args.image_only_shot or resume):
                shared[20]+=shared[21]-seed[21]
                shared[21]=seed[21]
                shared[[15,20]]+=args.rigid_joint_start*np.array([.008,.015])
            elif not (args.image_only_shot or resume):
                shared[[15,20,21]]+=args.rigid_joint_start*np.array([.008,.015,-.015])
            local=np.r_[0:3,4:13]
            for name,case in cases.items():
                shot=read(checkpoint/f'{name}.json')
                impact=shot['path'][-1]
                depth=(case.flight.basis@impact['positionM'])[2]
                base=np.r_[impact['seconds'],shot['bounceImagePx'],depth,impact['velocityMps'],shot['spinRps']]
                angles=shot['robotActuatorState']
                initial=np.r_[(base-case.anchor)/STATE_SCALE,
                              (shot['fittedLaunchVideoSeconds']-case.launch_anchor)/.035,
                              np.array([angles['elevationOffsetDeg'],angles['aimOffsetDeg']])/ANGLE_SIGMA]
                case.state=np.clip(initial,case.low,case.high)
                case.state[3]=0
                case.rigid_contact=True
                command_checks[case]={k:saved['shots'][name][k] for k in
                    ('commandWeight','commandTrainRmsPx','visualTrainRmsPx')}
            if args.image_only_shot:
                name=args.image_only_shot
                case=cases[name]
                indices=np.r_[0:3,4:10]
                initial=case.state.copy()
                def state_for(x):
                    state=initial.copy()
                    state[indices]=x[:len(indices)]
                    return state
                def physical_for(x):
                    parameters=shared.copy()
                    if len(x)>len(indices):
                        parameters[11:13]=x[-2:]
                    return parameters
                def objective(x):
                    errors=case.residual(state_for(x),physical_for(x))
                    return np.concatenate([e.ravel()*np.sqrt(18/len(e))/1.5 for e in errors])
                target=work/'image-only'/name
                target.mkdir(parents=True,exist_ok=True)
                low,high=case.low[indices],case.high[indices]
                for variant in ('shared-bounce','free-bounce'):
                    x0=initial[indices]
                    if variant=='free-bounce':
                        x0=np.r_[fit.x,shared[11:13]]
                        low,high=np.r_[low,SHARED_LO[11:13]],np.r_[high,SHARED_HI[11:13]]
                    starts=[x0,np.clip(np.r_[np.zeros(len(indices)),x0[len(indices):]],low,high)]
                    def robust_cost(x):
                        residual=objective(x)
                        return float(np.sum(4*(np.hypot(1,residual/2)-1)))
                    # The flight model is piecewise. Try a derivative-free
                    # start so a large numerical gradient cannot stall all fits.
                    coarse=minimize(robust_cost,x0,method='Powell',bounds=list(zip(low,high)),
                                    options=dict(maxfev=1600,ftol=1e-6))
                    starts.append(coarse.x)
                    fit=min((least_squares(objective,x,bounds=(low,high),loss='soft_l1',f_scale=2,
                                            max_nfev=100) for x in starts),key=lambda result:result.cost)
                    case.state=state_for(fit.x)
                    physical=physical_for(fit.x)
                    metrics=dict(heldOutRmsAfterPx=rms(case.residual(case.state,physical,held=True)),
                                 trainRmsPx=rms(case.residual(case.state,physical)),
                                 baselineHeldOutRmsPx=saved['shots'][name]['heldOutRmsAfterPx'],
                                 cost=fit.cost,status=fit.status,optimality=fit.optimality,
                                 activeBounds=fit.active_mask.tolist(),bounce=bounce_options(physical))
                    result=case.export_solution(physical,metrics)
                    result.pop('fittedLaunchVideoSeconds',None)
                    result.pop('robotActuatorState',None)
                    result['kind']='Images only · '+variant.replace('-',' ')
                    write(target/f'{variant}.json',result)
                    print(variant,'bounce time',result['bounceSeconds'],metrics,flush=True)
                    if variant=='shared-bounce':
                        visual_state=case.state.copy()
                command_indices=np.r_[indices,10:13]
                weight=command_checks[case]['commandWeight']
                launch=launch_for(case,shared)
                def compare_command(x):
                    state=initial.copy()
                    state[command_indices]=x
                    return case.residual(state,shared,launch,position_weight=weight,motion_weight=weight)
                control=least_squares(compare_command,visual_state[command_indices],
                    bounds=(case.low[command_indices],case.high[command_indices]),
                    loss='soft_l1',f_scale=2,max_nfev=100)
                case.state[command_indices]=control.x
                comparison=dict(heldOutRmsAfterPx=rms(case.residual(case.state,shared,held=True)),
                                weight=weight,status=control.status,cost=control.cost)
                write(target/'command-restart.json',comparison)
                print('command restored from image-only start',comparison,flush=True)
                return
            recoveries={}
            def recover_local(selected,stage):
                ranked=sorted(((max(rms(case.residual(case.state,shared))),name,case)
                               for name,case in cases.items() if case in selected),reverse=True)
                for error,name,case in ranked[:12]:
                    if error<1.5:
                        break
                    base=case.state.copy()
                    visual=np.r_[0:3,4:10]
                    def state_for(x,indices):
                        state=base.copy()
                        state[indices]=x
                        return state
                    def image_loss(x):
                        errors=case.residual(state_for(x,visual),shared)
                        return np.concatenate([e.ravel()*np.sqrt(18/len(e))/1.5 for e in errors])
                    def cost(residual):
                        return float(np.sum(4*(np.hypot(1,residual/2)-1)))
                    search=minimize(lambda x:cost(image_loss(x)),base[visual],method='Powell',
                                    bounds=list(zip(case.low[visual],case.high[visual])),
                                    options=dict(maxfev=1600,ftol=1e-6))
                    image=least_squares(image_loss,search.x,bounds=(case.low[visual],case.high[visual]),
                                        loss='soft_l1',f_scale=2,max_nfev=60).x
                    start=base.copy()
                    start[visual]=min((image,search.x),key=lambda x:cost(image_loss(x)))
                    launch=launch_for(case,shared)
                    target=command_checks[case]['commandWeight']
                    def objective(x,weight):
                        return case.residual(state_for(x,local),shared,launch,
                                             position_weight=weight,motion_weight=weight)
                    for fraction in (.1,.35,1.):
                        fit=least_squares(objective,start[local],args=(target*fraction,),
                            bounds=(case.low[local],case.high[local]),loss='soft_l1',f_scale=2,max_nfev=45)
                        start[local]=fit.x
                    before=cost(objective(base[local],target))
                    after=cost(objective(start[local],target))
                    accepted=after<before
                    if accepted:
                        case.state=start
                    recoveries.setdefault(name,[]).append(dict(stage=stage,accepted=accepted,
                        objectiveBefore=before,objectiveAfter=after,
                        trainRmsBefore=error,trainRmsAfter=max(rms(case.residual(case.state,shared)))))

            if args.wide_joint and not resume:
                local_update()
                recover_local(all_cases,'before-joint')
                print('wide starts attempted',len(recoveries),flush=True)
            size=len(active)
            local_size=len(local)
            noise_scale=1.
            command_whiteners=None
            def pack(scaled,states):
                return np.r_[scaled,np.concatenate(states)]
            def joint_residual(x, blocks=False):
                q=from_active(x[:size])
                states=np.zeros((len(train),len(train[0].state)))
                states[:,local]=x[size:].reshape(len(train),local_size)
                robot=launches(bridge,train,q,rotation,camera_position,states)
                terms=[shot_residual(case,state,q,launch,noise_scale,command_whiteners)
                       for case,state,launch in zip(train,states,robot)]
                return terms if blocks else np.r_[np.concatenate(terms),2*x[:size]]
            x=pack(((shared-seed)/scale)[active],[case.state[local] for case in train])
            low=pack(((lower-seed)/scale)[active],[case.low[local] for case in train])
            high=pack(((upper-seed)/scale)[active],[case.high[local] for case in train])
            sizes=[len(term) for term in joint_residual(x,blocks=True)]
            sparsity=joint_sparsity(sizes,size,local_size,size)
            schedule=[(1.,args.joint_max_evaluations,1e-5)]
            if args.joint_noise_continuation:
                schedule=[(4.,55,5e-4),(2.4,55,5e-4),(1.44,55,5e-4),
                          (1.,70,1e-4),(1.,100,1e-5)]
            covariance_diagnostics=None
            if args.joint_residual_covariance and not resume:
                robot=launches(bridge,train,shared,rotation,camera_position,[case.state for case in train])
                axes,excess,covariances=launch_whitening(train,[case.state for case in train],shared,robot)
                covariance_diagnostics=dict(initialCovariances=[c.tolist() for c in covariances],
                                            initialSigmaMultipliers=(1+excess).tolist())
                schedule=[(1.,55,5e-4),(.6,55,5e-4),(.36,55,5e-4),(0.,70,1e-4),(0.,450,1e-6)]
            stages=[]
            if resume:
                covariance_diagnostics=saved['jointRefinement']['commandResidualCovariance']
                schedule=[(0.,args.resume_joint_evaluations,1e-6)]
                stages=list(saved['jointRefinement']['stages'])
            for noise_scale,budget,tolerance in schedule:
                stage_scale=noise_scale
                if args.joint_residual_covariance:
                    command_whiteners=((axes*(1/(1+stage_scale*excess))[:,None,:])@axes.transpose(0,2,1)
                                       if stage_scale else None)
                    noise_scale=1.
                fit,report=solve_joint_stage(joint_residual,x,low,high,sparsity,budget,tolerance)
                x=fit.x
                stages.append(dict(noiseScale=None if covariance_diagnostics else noise_scale,
                                   covarianceExcessScale=stage_scale if covariance_diagnostics else None,**report))
                print('joint stage',stages[-1],flush=True)
            shared=from_active(fit.x[:size])
            for case,state in zip(train,fit.x[size:].reshape(len(train),local_size)):
                case.state[local]=state
            joint_status=dict(cost=fit.cost,evaluations=fit.nfev,status=fit.status,
                              optimality=fit.optimality,perturbation=args.rigid_joint_start,
                              anchoredWheelLink=args.anchor_wheel_link,stages=stages)
            if covariance_diagnostics:
                joint_status['commandResidualCovariance']=covariance_diagnostics
            local_update([case for case in all_cases if case not in train])
            if args.wide_joint:
                if resume:
                    recoveries=saved['jointRefinement'].get('wideStartRecoveries',{})
                recover_local([case for case in all_cases if case not in train],'held-out-local')
                joint_status['wideStartRecoveries']=recoveries

        sigmas = [] if joint_status is not None else [cases[names[0]].contact_sigma_m]
        if args.contact_continuation and sigmas:
            sigmas.insert(0,.002)
        for sigma in sigmas:
            for case in all_cases:
                case.contact_sigma_m=sigma
            for iteration in range(4):
                local_update()
                scaled=least_squares(shared_residual,((shared-seed)/scale)[active],
                    bounds=(((lower-seed)/scale)[active],((upper-seed)/scale)[active]),
                    loss='soft_l1',f_scale=2,max_nfev=10).x
                shared=from_active(scaled)
                print('contact sigma (mm)',sigma*1000,'pass',iteration+1,
                      'table offset',round(shared[15],4),'friction',round(shared[12],4),flush=True)
        if joint_status is None:
            local_update()
        if args.robust_commands and joint_status is None:
            for iteration in range(3):
                check_commands()
                scaled=least_squares(shared_residual,((shared-seed)/scale)[active],
                    bounds=(((lower-seed)/scale)[active],((upper-seed)/scale)[active]),
                    loss='soft_l1',f_scale=2,max_nfev=10).x
                shared=from_active(scaled)
                print('robust command pass',iteration+1,'downweighted',
                      sum(x['commandWeight']<.5 for x in command_checks.values()),flush=True)
            check_commands()
        results={}
        for name,case in cases.items():
            after=rms(case.residual(case.state,shared,held=True))
            delta=case.state[:10]*STATE_SCALE
            metrics=dict(heldOutRmsBeforePx=baseline[name],heldOutRmsAfterPx=after,
                contactShiftMs=float(1000*delta[0]),contactShiftPx=float(np.linalg.norm(delta[1:3])),
                incomingFrames=len(case.times[0]),postFrames=len(case.times[1]))
            metrics.update(command_checks.get(case,{}))
            result=case.export_solution(shared,metrics)
            center=np.array(result['path'][-1]['positionM'])
            metrics['planeErrorMm']=float(1000*(normal(shared)@center-shared[15]-case.flight.diameter/2))
            results[name]=metrics
            write(output/f'{name}.json',result)
        write(output/'summary.json',dict(robot=dict(zip(LABELS,shared[:11].tolist())),
              table=dict(normalCameraGravity=normal(shared).tolist(),surfaceOffsetM=float(shared[15])),
              bounce=bounce_options(shared),physics=dict(dragScale=float(shared[16]),magnusScale=float(shared[17]),
                  **({'magnusBreakpointBlendRadPerSec':4.} if args.blend_magnus_breakpoints else {})),
              trainingShots=training,shots=results,robotPlacementConstraint=placement,
              launchPositionSigmaM=.001 if args.fit_launch_geometry else .002 if args.tight_wheel_release else .05,
              robotGeometry=geometry_options(shared),
              robotGeometryPrior={k:dict(nominalM=nominal[k],sigmaM=float(s)) for k,s in zip(GEOMETRY_NAMES,GEOMETRY_SIGMA)} if nominal else None,
              launchPositionPriorLoss='quadratic' if args.tight_wheel_release else 'soft_l1',
              contactPositionSigmaM=.012 if args.quadratic_contact_mm is None else args.quadratic_contact_mm/1000,
              contactPositionPriorLoss=('exact' if joint_status is not None else
                                        'soft_l1' if args.quadratic_contact_mm is None else 'quadratic'),
              jointRefinement=joint_status,
              nearImpactCenterSigmaPx=args.near_impact_sigma_px,
              impactTimingEvidence=('image endpoints + audio cue' if args.with_audio_cue else
                  'image endpoints only' if args.visual_endpoints else 'image/audio-initialized trajectories')))
        print('shots',len(results),'rebound detections',sum(s['postFrames'] for s in results.values()))
    finally:
        if bridge:
            bridge.close()


if __name__=='__main__':
    main()
