"""Continuous appearance affinity, not a semantic segmentation probability."""
import cv2
import numpy as np


def color_scores(bgr, hue_min=70, hue_max=280, hue_softness=20,
                 min_saturation=0.15, saturation_softness=0.06,
                 max_value=0.60, value_softness=0.12):
    hsv = cv2.cvtColor(bgr.astype(np.float32) / 255, cv2.COLOR_BGR2HSV)
    hue, saturation, value = cv2.split(hsv)
    def sigmoid(x):
        return 0.5 * (1 + np.tanh(x / 2))
    distance = np.abs((hue - (hue_min + hue_max) / 2 + 180) % 360 - 180)
    hue_score = sigmoid(((hue_max - hue_min) / 2 - distance) / hue_softness)
    saturation_score = sigmoid((saturation - min_saturation) / saturation_softness)
    darkness = sigmoid((max_value - value) / value_softness)
    return {'green_blue': hue_score, 'saturation': saturation_score, 'darkness': darkness,
            'color_affinity': hue_score * saturation_score * darkness}


def surface_scores(bgr, model, window=7):
    keys = ('hue_min', 'hue_max', 'hue_softness', 'min_saturation',
            'saturation_softness', 'max_value', 'value_softness')
    maps = (learned_color_scores(bgr, model) if model.get('type') == 'lab_gmm_likelihood_ratio'
            else color_scores(bgr, **{k: model[k] for k in keys}))
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    gx = cv2.Sobel(gray, -1, 1, 0, scale=1/8)
    gy = cv2.Sobel(gray, -1, 0, 1, scale=1/8)
    local_gradient = cv2.boxFilter(cv2.magnitude(gx, gy), -1, (window, window))
    maps['smoothness'] = np.exp(-local_gradient / model['smooth_scale'])
    # Keep color evidence at each pixel: averaging it here would fill in lines.
    maps['surface_response'] = maps['color_affinity'] * maps['smoothness']
    return maps


def learned_color_scores(bgr, model):
    lab = cv2.cvtColor(bgr.astype(np.float32)/255, cv2.COLOR_BGR2LAB)
    f = lab / np.array([100,128,128], np.float32)
    def log_density(mixture):
        values=[]
        for weight,mean,variance in zip(mixture['weights'],mixture['means'],mixture['variances']):
            variance=np.asarray(variance,np.float32)
            delta=f-np.asarray(mean,np.float32)
            values.append(np.log(max(weight,1e-12))-.5*np.sum(delta*delta/variance+np.log(2*np.pi*variance),axis=-1))
        values=np.stack(values)
        maximum=values.max(axis=0)
        return maximum+np.log(np.exp(values-maximum).sum(axis=0))
    surface=log_density(model['surface']);background=log_density(model['background'])
    # Equal class priors avoid treating annotation area as real-world prevalence.
    odds=surface-background
    return {'color_affinity':np.float32(.5*(1+np.tanh(odds/2)))}
