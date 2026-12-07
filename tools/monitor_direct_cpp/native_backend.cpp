#include <ceres/ceres.h>
#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <memory>
#include <limits>
#include <map>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace py = pybind11;

namespace {

double regularized_gamma_q(double a, double x) {
  if (!(a > 0.0) || x < 0.0 || !std::isfinite(a) || std::isnan(x)) {
    return std::numeric_limits<double>::quiet_NaN();
  }
  if (x == 0.0) return 1.0;
  const double log_scale = -x + a * std::log(x) - std::lgamma(a);
  constexpr int kMaxIterations = 1000;
  constexpr double kEpsilon = 2e-15;
  constexpr double kFloor = 1e-300;
  if (x < a + 1.0) {
    double ap = a;
    double term = 1.0 / a;
    double sum = term;
    for (int n = 1; n <= kMaxIterations; ++n) {
      ap += 1.0;
      term *= x / ap;
      sum += term;
      if (std::abs(term) <= std::abs(sum) * kEpsilon) break;
    }
    const double p = sum * std::exp(log_scale);
    return std::clamp(1.0 - p, 0.0, 1.0);
  }
  double b = x + 1.0 - a;
  double c = 1.0 / kFloor;
  double d = 1.0 / std::max(std::abs(b), kFloor);
  if (b < 0.0) d = -d;
  double h = d;
  for (int i = 1; i <= kMaxIterations; ++i) {
    const double fi = static_cast<double>(i);
    const double an = -fi * (fi - a);
    b += 2.0;
    d = an * d + b;
    if (std::abs(d) < kFloor) d = kFloor;
    c = b + an / c;
    if (std::abs(c) < kFloor) c = kFloor;
    d = 1.0 / d;
    const double delta = d * c;
    h *= delta;
    if (std::abs(delta - 1.0) <= kEpsilon) break;
  }
  const double q = std::exp(log_scale) * h;
  if (q < std::numeric_limits<double>::denorm_min()) return 0.0;
  return std::clamp(q, 0.0, 1.0);
}

double quantized_ggd_nll(double residual, double mu, double alpha, double beta,
                         double quantization_step) {
  if (!(std::isfinite(residual) && std::isfinite(mu) && std::isfinite(alpha) &&
        std::isfinite(beta) && std::isfinite(quantization_step) && alpha > 0.0 &&
        beta > 0.0 && quantization_step > 0.0)) {
    return std::numeric_limits<double>::quiet_NaN();
  }
  const double lower = residual - 0.5 * quantization_step;
  const double upper = residual + 0.5 * quantization_step;
  const double shape = 1.0 / beta;
  const double z_lower = std::pow(std::abs((lower - mu) / alpha), beta);
  const double z_upper = std::pow(std::abs((upper - mu) / alpha), beta);
  const double q_lower = regularized_gamma_q(shape, z_lower);
  const double q_upper = regularized_gamma_q(shape, z_upper);
  double probability;
  if (upper <= mu) {
    probability = 0.5 * (q_upper - q_lower);
  } else if (lower >= mu) {
    probability = 0.5 * (q_lower - q_upper);
  } else {
    probability = 1.0 - 0.5 * q_lower - 0.5 * q_upper;
  }
  if (std::isfinite(probability) &&
      probability >= std::numeric_limits<double>::min()) {
    return -std::log(std::max(probability, std::numeric_limits<double>::min()));
  }
  const double midpoint = 0.5 * (lower + upper);
  const double standardized = std::abs((midpoint - mu) / alpha);
  const double log_density = std::log(beta) - std::log(2.0) - std::log(alpha) -
      std::lgamma(1.0 / beta) - std::pow(standardized, beta);
  return -(log_density + std::log(quantization_step));
}

py::array_t<double> quantized_ggd_nll_array(
    py::array_t<double, py::array::c_style | py::array::forcecast> residuals,
    py::array_t<double, py::array::c_style | py::array::forcecast> mu,
    py::array_t<double, py::array::c_style | py::array::forcecast> alpha,
    py::array_t<double, py::array::c_style | py::array::forcecast> beta,
    double quantization_step) {
  if (residuals.size() != mu.size() || residuals.size() != alpha.size() ||
      residuals.size() != beta.size() || residuals.ndim() != 1 || mu.ndim() != 1 ||
      alpha.ndim() != 1 || beta.ndim() != 1) {
    throw std::invalid_argument("GGD residual and parameter arrays must be matching vectors.");
  }
  py::array_t<double> output(residuals.size());
  const auto* residual_ptr = static_cast<const double*>(residuals.request().ptr);
  const auto* mu_ptr = static_cast<const double*>(mu.request().ptr);
  const auto* alpha_ptr = static_cast<const double*>(alpha.request().ptr);
  const auto* beta_ptr = static_cast<const double*>(beta.request().ptr);
  auto* output_ptr = static_cast<double*>(output.request().ptr);
  {
    py::gil_scoped_release release;
    for (py::ssize_t i = 0; i < residuals.size(); ++i) {
      output_ptr[i] = quantized_ggd_nll(residual_ptr[i], mu_ptr[i], alpha_ptr[i],
                                        beta_ptr[i], quantization_step);
    }
  }
  return output;
}

std::array<double, 3> noise_parameters_for_feature(
    double intensity, double gx, double gy, const double* table,
    int intensity_bins, double gx_edge_low, double gx_edge_high) {
  intensity = std::clamp(intensity, 0.0, 255.0);
  gx = std::clamp(gx, -1.0, 1.0);
  gy = std::clamp(gy, -1.0, 1.0);
  const std::array<double, 3> values = {intensity, gx, gy};
  const std::array<int, 3> counts = {intensity_bins, 3, 3};
  std::array<std::vector<double>, 3> centers = {{
      std::vector<double>(static_cast<std::size_t>(intensity_bins)),
      {(gx_edge_low - 1.0) / 2.0, (gx_edge_low + gx_edge_high) / 2.0,
       (gx_edge_high + 1.0) / 2.0},
      {(gx_edge_low - 1.0) / 2.0, (gx_edge_low + gx_edge_high) / 2.0,
       (gx_edge_high + 1.0) / 2.0}}};
  for (int i = 0; i < intensity_bins; ++i) {
    centers[0][i] = (static_cast<double>(i) + 0.5) * 256.0 / intensity_bins;
  }

  std::array<int, 3> lower{}, upper{};
  std::array<double, 3> fraction{};
  for (int axis = 0; axis < 3; ++axis) {
    int high = 0;
    while (high < counts[axis] && centers[axis][high] <= values[axis]) ++high;
    upper[axis] = std::clamp(high, 0, counts[axis] - 1);
    lower[axis] = std::clamp(high - 1, 0, counts[axis] - 1);
    if (upper[axis] != lower[axis]) {
      fraction[axis] = (values[axis] - centers[axis][lower[axis]]) /
          (centers[axis][upper[axis]] - centers[axis][lower[axis]]);
    }
  }

  std::array<double, 3> weighted{};
  double weight_sum = 0.0;
  for (int xi = 0; xi < 2; ++xi) {
    const int ix = xi ? upper[0] : lower[0];
    const double wx = xi ? fraction[0] : 1.0 - fraction[0];
    for (int yi = 0; yi < 2; ++yi) {
      const int iy = yi ? upper[1] : lower[1];
      const double wy = yi ? fraction[1] : 1.0 - fraction[1];
      for (int zi = 0; zi < 2; ++zi) {
        const int iz = zi ? upper[2] : lower[2];
        const double wz = zi ? fraction[2] : 1.0 - fraction[2];
        const double weight = wx * wy * wz;
        if (!(weight > 0.0)) continue;
        const std::size_t offset =
            ((static_cast<std::size_t>(ix) * 3 + iy) * 3 + iz) * 3;
        const double* params = table + offset;
        if (!(std::isfinite(params[0]) && std::isfinite(params[1]) &&
              std::isfinite(params[2]))) continue;
        weighted[0] += weight * params[0];
        weighted[1] += weight * std::log(std::max(params[1], 1e-300));
        weighted[2] += weight * std::log(std::max(params[2], 1e-300));
        weight_sum += weight;
      }
    }
  }
  if (weight_sum > 0.0) {
    return {weighted[0] / weight_sum, std::exp(weighted[1] / weight_sum),
            std::exp(weighted[2] / weight_sum)};
  }

  const int feature_intensity = std::clamp(
      static_cast<int>(std::floor(intensity / 256.0 * intensity_bins)),
      0, intensity_bins - 1);
  const int feature_gx = (gx < gx_edge_low) ? 0 : (gx < gx_edge_high ? 1 : 2);
  const int feature_gy = (gy < gx_edge_low) ? 0 : (gy < gx_edge_high ? 1 : 2);
  int best_distance = std::numeric_limits<int>::max();
  std::array<double, 3> best{};
  bool found = false;
  for (int ix = 0; ix < intensity_bins; ++ix) {
    for (int iy = 0; iy < 3; ++iy) {
      for (int iz = 0; iz < 3; ++iz) {
        const std::size_t offset =
            ((static_cast<std::size_t>(ix) * 3 + iy) * 3 + iz) * 3;
        const double* params = table + offset;
        if (!(std::isfinite(params[1]) && params[1] > 0.0)) continue;
        const int di = ix - feature_intensity;
        const int dx = iy - feature_gx;
        const int dy = iz - feature_gy;
        const int distance = di * di + dx * dx + dy * dy;
        if (distance < best_distance) {
          best_distance = distance;
          best = {params[0], params[1], params[2]};
          found = true;
        }
      }
    }
  }
  if (!found || !std::isfinite(best[0]) || !std::isfinite(best[1]) ||
      !std::isfinite(best[2]) || !(best[1] > 0.0) || !(best[2] > 0.0)) {
    throw std::invalid_argument("Noise model has no valid fitted cells.");
  }
  return best;
}

py::array_t<double> noise_model_parameters_array(
    py::array_t<double, py::array::c_style | py::array::forcecast> features,
    py::array_t<double, py::array::c_style | py::array::forcecast> table,
    std::vector<double> gradient_edges) {
  if (features.ndim() != 2 || features.shape(1) != 3 || table.ndim() != 4 ||
      table.shape(0) < 1 || table.shape(1) != 3 || table.shape(2) != 3 ||
      table.shape(3) != 3 || gradient_edges.size() != 2 ||
      !std::isfinite(gradient_edges[0]) || !std::isfinite(gradient_edges[1]) ||
      gradient_edges[0] >= gradient_edges[1]) {
    throw std::invalid_argument("Noise features/table/gradient edges have invalid shapes or values.");
  }
  const auto* feature_ptr = static_cast<const double*>(features.request().ptr);
  const auto* table_ptr = static_cast<const double*>(table.request().ptr);
  const int intensity_bins = static_cast<int>(table.shape(0));
  py::array_t<double> output({features.shape(0), static_cast<py::ssize_t>(3)});
  auto* output_ptr = static_cast<double*>(output.request().ptr);
  {
    py::gil_scoped_release release;
    for (py::ssize_t i = 0; i < features.shape(0); ++i) {
      const auto parameters = noise_parameters_for_feature(
          feature_ptr[3 * i], feature_ptr[3 * i + 1], feature_ptr[3 * i + 2],
          table_ptr, intensity_bins, gradient_edges[0], gradient_edges[1]);
      std::copy(parameters.begin(), parameters.end(), output_ptr + 3 * i);
    }
  }
  return output;
}

struct Capture {
  int pose_id = 0;
  int source_width = 0;
  int source_height = 0;
  int camera_width = 0;
  int camera_height = 0;
  int sampling_factor = 1;
  int gain_width = 0;
  int gain_height = 0;
  int blur_samples = 0;
  int pixels = 0;
  int render_pixels = 0;
  int prior_pixels = 0;
  int observation_frames = 0;
  int likelihood_observations = 0;
  int noise_intensity_bins = 0;
  double noise_gradient_edge_low = -0.02;
  double noise_gradient_edge_high = 0.02;
  double view_gain = 1.0;
  double view_offset = 0.0;
  double black_code = 0.0;
  std::array<double, 5> local_angle_black_shift{};
  std::array<double, 5> local_angle_gain_delta{};
  std::array<double, 16> spatial_residual_coefficients{};
  bool use_local_angle_response = false;
  bool use_spatial_residual = false;
  bool quantize_view = false;
  std::vector<float> source;
  std::vector<float> camera_gain;
  std::vector<float> camera_xy;
  std::vector<float> spatial_camera_xy;
  std::vector<double> blur_weights;
  std::vector<double> measurement;
  std::vector<double> observation_frames_data;
  std::vector<double> noise_table;
};

struct BoundaryObservation {
  int pose_id = 0;
  int points = 0;
  std::vector<double> surface_points;
  std::vector<double> image_points;
  std::vector<double> normals;
  std::vector<double> weights;
};

template <typename T, int Flags>
std::vector<T> copy_array(const py::array_t<T, Flags>& value, const char* name) {
  auto info = value.request();
  if (info.ndim < 1) {
    throw std::invalid_argument(std::string(name) + " must have at least one dimension.");
  }
  const auto* begin = static_cast<const T*>(info.ptr);
  return std::vector<T>(begin, begin + info.size);
}

std::array<double, 3> rotate_axis_angle(const double* angle_axis,
                                        const std::array<double, 3>& point) {
  const double theta2 = angle_axis[0] * angle_axis[0] +
                        angle_axis[1] * angle_axis[1] +
                        angle_axis[2] * angle_axis[2];
  double a, b;
  if (theta2 < 1e-16) {
    a = 1.0 - theta2 / 6.0;
    b = 0.5 - theta2 / 24.0;
  } else {
    const double theta = std::sqrt(theta2);
    a = std::sin(theta) / theta;
    b = (1.0 - std::cos(theta)) / theta2;
  }
  const std::array<double, 3> cross1 = {
      angle_axis[1] * point[2] - angle_axis[2] * point[1],
      angle_axis[2] * point[0] - angle_axis[0] * point[2],
      angle_axis[0] * point[1] - angle_axis[1] * point[0]};
  const std::array<double, 3> cross2 = {
      angle_axis[1] * cross1[2] - angle_axis[2] * cross1[1],
      angle_axis[2] * cross1[0] - angle_axis[0] * cross1[2],
      angle_axis[0] * cross1[1] - angle_axis[1] * cross1[0]};
  return {point[0] + a * cross1[0] + b * cross2[0],
          point[1] + a * cross1[1] + b * cross2[1],
          point[2] + a * cross1[2] + b * cross2[2]};
}

bool camera_to_source(const double* camera, const double* pose,
                      const std::array<double, 5>& distortion,
                      int source_width, int source_height,
                      double display_width_mm, double display_height_mm,
                      double radius_mm, double camera_x, double camera_y,
                      double* source_x, double* source_y,
                      double* local_angle_x = nullptr,
                      double* local_angle_y = nullptr) {
  if (!(camera[0] > 0.0 && camera[1] > 0.0)) return false;
  const double xd = (camera_x - camera[2]) / camera[0];
  const double yd = (camera_y - camera[3]) / camera[1];
  const double k1 = distortion[0], k2 = distortion[1];
  const double p1 = distortion[2], p2 = distortion[3], k3 = distortion[4];
  double x = xd, y = yd;
  // Invert OpenCV's five-coefficient Brown-Conrady model by fixed-point steps.
  for (int i = 0; i < 10; ++i) {
    const double r2 = x * x + y * y;
    const double radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
    if (std::abs(radial) < 1e-12) return false;
    const double delta_x = 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x);
    const double delta_y = p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y;
    x = (xd - delta_x) / radial;
    y = (yd - delta_y) / radial;
  }
  const std::array<double, 3> inverse_rotation = {-pose[0], -pose[1], -pose[2]};
  const std::array<double, 3> origin_rotated = rotate_axis_angle(
      inverse_rotation.data(), {pose[3], pose[4], pose[5]});
  const std::array<double, 3> origin = {-origin_rotated[0], -origin_rotated[1],
                                         -origin_rotated[2]};
  const std::array<double, 3> direction = rotate_axis_angle(
      inverse_rotation.data(), {x, y, 1.0});

  double hit_x, hit_y, hit_z;
  if (radius_mm == 0.0) {
    if (std::abs(direction[2]) < 1e-12) return false;
    const double distance = -origin[2] / direction[2];
    if (!(distance > 1e-8)) return false;
    hit_x = origin[0] + distance * direction[0];
    hit_y = origin[1] + distance * direction[1];
    hit_z = 0.0;
  } else {
    const double relative_z = origin[2] + radius_mm;
    const double a = direction[0] * direction[0] + direction[2] * direction[2];
    const double b = 2.0 * (origin[0] * direction[0] + relative_z * direction[2]);
    const double c = origin[0] * origin[0] + relative_z * relative_z - radius_mm * radius_mm;
    if (!(a > 1e-15)) return false;
    const double discriminant = b * b - 4.0 * a * c;
    if (discriminant < 0.0) return false;
    const double root = std::sqrt(std::max(0.0, discriminant));
    const double first = (-b - root) / (2.0 * a);
    const double second = (-b + root) / (2.0 * a);
    const double distance = first > 1e-8 && (second <= 1e-8 || first < second)
                                ? first
                                : second;
    if (!(distance > 1e-8)) return false;
    hit_x = origin[0] + distance * direction[0];
    hit_y = origin[1] + distance * direction[1];
    hit_z = origin[2] + distance * direction[2];
  }
  const double screen_x = radius_mm == 0.0
                              ? hit_x
                              : radius_mm * std::atan2(hit_x, hit_z + radius_mm);
  if (local_angle_x != nullptr && local_angle_y != nullptr) {
    const double theta = radius_mm == 0.0 ? 0.0 : screen_x / radius_mm;
    const std::array<double, 3> normal = {-std::sin(theta), 0.0, -std::cos(theta)};
    const std::array<double, 3> tangent = {std::cos(theta), 0.0, -std::sin(theta)};
    const std::array<double, 3> toward_camera = {origin[0] - hit_x,
                                                 origin[1] - hit_y,
                                                 origin[2] - hit_z};
    const double normal_component = toward_camera[0] * normal[0] +
                                    toward_camera[2] * normal[2];
    const double horizontal_component = toward_camera[0] * tangent[0] +
                                        toward_camera[2] * tangent[2];
    *local_angle_x = std::atan2(horizontal_component, normal_component);
    *local_angle_y = std::atan2(toward_camera[1],
        std::hypot(normal_component, horizontal_component));
  }
  *source_x = (screen_x / display_width_mm + 0.5) * source_width - 0.5;
  *source_y = (hit_y / display_height_mm + 0.5) * source_height - 0.5;
  return *source_x >= -1.0 && *source_x <= source_width &&
         *source_y >= -1.0 && *source_y <= source_height;
}

double bilinear_zero_border(const std::vector<float>& image, int width, int height,
                            double x, double y) {
  const int x0 = static_cast<int>(std::floor(x));
  const int y0 = static_cast<int>(std::floor(y));
  const double fx = x - x0, fy = y - y0;
  double value = 0.0;
  for (int dy = 0; dy <= 1; ++dy) {
    const int iy = y0 + dy;
    if (iy < 0 || iy >= height) continue;
    const double wy = dy ? fy : 1.0 - fy;
    for (int dx = 0; dx <= 1; ++dx) {
      const int ix = x0 + dx;
      if (ix < 0 || ix >= width) continue;
      const double wx = dx ? fx : 1.0 - fx;
      value += static_cast<double>(image[static_cast<std::size_t>(iy) * width + ix]) * wx * wy;
    }
  }
  return value;
}

double output_code_spatial_residual(
    const Capture& capture, const double* camera, const double* pose,
    const std::array<double, 5>& distortion, double display_width_mm,
    double display_height_mm, double radius_mm, int pixel) {
  if (!capture.use_spatial_residual || pixel < 0 || pixel >= capture.render_pixels) {
    return 0.0;
  }
  const std::size_t xy_index = static_cast<std::size_t>(pixel) * 2;
  const double native_x = capture.spatial_camera_xy[xy_index];
  const double native_y = capture.spatial_camera_xy[xy_index + 1];
  const double factor = static_cast<double>(capture.sampling_factor);
  const double render_x = factor * (native_x + 0.5) - 0.5;
  const double render_y = factor * (native_y + 0.5) - 0.5;
  double source_x = -2.0, source_y = -2.0;
  double angle_x = 0.0, angle_y = 0.0;
  if (!camera_to_source(camera, pose, distortion, capture.source_width,
                        capture.source_height, display_width_mm,
                        display_height_mm, radius_mm, render_x, render_y,
                        &source_x, &source_y, &angle_x, &angle_y) ||
      source_x < 0.0 || source_x >= capture.source_width ||
      source_y < 0.0 || source_y >= capture.source_height) {
    return 0.0;
  }
  const double x = native_x / std::max(capture.camera_width - 1, 1);
  const double y = native_y / std::max(capture.camera_height - 1, 1);
  const double u = source_x / std::max(capture.source_width - 1, 1);
  const double v = source_y / std::max(capture.source_height - 1, 1);
  const auto& c = capture.spatial_residual_coefficients;
  return c[0] + x * (c[1] + c[3] * x + c[4] * y) +
         y * (c[2] + c[5] * y) +
         u * (c[6] + c[8] * u + c[9] * v) +
         v * (c[7] + c[10] * v) +
         angle_x * (c[11] + c[14] * angle_x + c[13] * angle_y) +
         angle_y * (c[12] + c[15] * angle_y);
}

double capture_prediction(const Capture& capture, const double* camera,
                          const double* pose, const std::array<double, 5>& distortion,
                          double display_width_mm, double display_height_mm,
                          double radius_mm, int pixel) {
  double blurred = 0.0;
  for (int k = 0; k < capture.blur_samples; ++k) {
    const std::size_t xy_index =
        (static_cast<std::size_t>(k) * capture.render_pixels + pixel) * 2;
    double source_x = -2.0, source_y = -2.0;
    double local_angle_x = 0.0, local_angle_y = 0.0;
    const double camera_x = capture.camera_xy[xy_index];
    const double camera_y = capture.camera_xy[xy_index + 1];
    double value = 0.0;
    if (camera_to_source(camera, pose, distortion, capture.source_width,
                         capture.source_height,
                         display_width_mm, display_height_mm, radius_mm,
                         camera_x, camera_y, &source_x, &source_y,
                         capture.use_local_angle_response ? &local_angle_x : nullptr,
                         capture.use_local_angle_response ? &local_angle_y : nullptr)) {
      value = bilinear_zero_border(capture.source, capture.source_width,
                                   capture.source_height, source_x, source_y);
      if (capture.use_local_angle_response) {
        const std::array<double, 5> features = {
            local_angle_x, local_angle_y, local_angle_x * local_angle_x,
            local_angle_y * local_angle_y, local_angle_x * local_angle_y};
        double black_shift = 0.0, gain_delta = 0.0;
        for (int i = 0; i < 5; ++i) {
          black_shift += features[i] * capture.local_angle_black_shift[i];
          gain_delta += features[i] * capture.local_angle_gain_delta[i];
        }
        value = std::clamp((1.0 + gain_delta) * value + black_shift, 0.0, 255.0);
      }
    }
    if (!capture.camera_gain.empty()) {
      const int ix = static_cast<int>(std::floor(camera_x + 0.5));
      const int iy = static_cast<int>(std::floor(camera_y + 0.5));
      if (ix >= 0 && ix < capture.gain_width && iy >= 0 && iy < capture.gain_height) {
        value *= capture.camera_gain[static_cast<std::size_t>(iy) * capture.gain_width + ix];
      } else {
        value = 0.0;
      }
    }
    value += capture.black_code;
    blurred += capture.blur_weights[k] * value;
  }
  if (capture.use_spatial_residual) {
    blurred += output_code_spatial_residual(
        capture, camera, pose, distortion, display_width_mm,
        display_height_mm, radius_mm, pixel);
  }
  const double corrected = capture.view_gain * blurred + capture.view_offset;
  // The dense renderer preserves signed luma after adding this output-code
  // residual. Keep the legacy clipping path unchanged when no model is active.
  if (capture.use_spatial_residual && !capture.quantize_view &&
      capture.view_gain == 1.0 && capture.view_offset == 0.0) {
    return corrected;
  }
  const double clipped = std::clamp(corrected, 0.0, 255.0);
  return capture.quantize_view ? std::nearbyint(clipped) : clipped;
}

struct CaptureResidual {
  std::shared_ptr<const Capture> capture;
  std::array<double, 5> distortion{};
  double display_width_mm = 0.0;
  double display_height_mm = 0.0;
  double radius_mm = 0.0;
  int sampling_factor = 1;
  std::array<double, 6> fixed_pose{};
  bool optimize_pose = false;
  bool optimize_radius = false;

  bool operator()(double const* const* parameters, double* residuals) const {
    const double* camera = parameters[0];
    const double* pose = optimize_pose ? parameters[1] : fixed_pose.data();
    const double radius = optimize_radius
        ? parameters[optimize_pose ? 2 : 1][0]
        : radius_mm;
    std::array<double, 4> scaled_camera = {
        camera[0] * sampling_factor,
        camera[1] * sampling_factor,
        sampling_factor * (camera[2] + 0.5) - 0.5,
        sampling_factor * (camera[3] + 0.5) - 0.5};
    if (capture->observation_frames > 0) {
      for (int pixel = 0; pixel < capture->pixels; ++pixel) {
        std::array<double, 9> neighborhood{};
        for (int neighbor = 0; neighbor < 9; ++neighbor) {
          neighborhood[neighbor] = capture_prediction(
              *capture, scaled_camera.data(), pose, distortion, display_width_mm,
              display_height_mm, radius, pixel * 9 + neighbor);
        }
        const double gx = ((neighborhood[2] + 2.0 * neighborhood[5] +
                            neighborhood[8]) -
                           (neighborhood[0] + 2.0 * neighborhood[3] +
                            neighborhood[6])) / (8.0 * 255.0);
        const double gy = ((neighborhood[6] + 2.0 * neighborhood[7] +
                            neighborhood[8]) -
                           (neighborhood[0] + 2.0 * neighborhood[1] +
                            neighborhood[2])) / (8.0 * 255.0);
        const auto noise = noise_parameters_for_feature(
            neighborhood[4], gx, gy, capture->noise_table.data(),
            capture->noise_intensity_bins, capture->noise_gradient_edge_low,
            capture->noise_gradient_edge_high);
        for (int frame = 0; frame < capture->observation_frames; ++frame) {
          const std::size_t output_index =
              static_cast<std::size_t>(frame) * capture->pixels + pixel;
          const double observed = capture->observation_frames_data[output_index];
          if (!(observed > 0.0 && observed < 255.0)) {
            residuals[output_index] = 0.0;
            continue;
          }
          const double nll = quantized_ggd_nll(
              observed - neighborhood[4], noise[0], noise[1], noise[2], 1.0);
          if (!std::isfinite(nll) || nll < 0.0) return false;
          residuals[output_index] = std::sqrt(2.0 * nll);
        }
      }
    } else {
      for (int pixel = 0; pixel < capture->pixels; ++pixel) {
        const double predicted = capture_prediction(
            *capture, scaled_camera.data(), pose, distortion, display_width_mm,
            display_height_mm, radius, pixel);
        residuals[pixel] = predicted - capture->measurement[pixel];
      }
    }
    return true;
  }
};

struct CameraPrior {
  std::array<double, 4> center{};
  std::array<double, 4> scale{};
  double weight = 0.0;
  template <typename T>
  bool operator()(const T* camera, T* residuals) const {
    for (int i = 0; i < 4; ++i) {
      residuals[i] = (camera[i] - T(center[i])) * T(scale[i] * weight);
    }
    return true;
  }
};

struct RadiusPrior {
  double center = 3800.0;
  double inverse_sigma_weight = 0.0;
  template <typename T>
  bool operator()(const T* radius, T* residuals) const {
    residuals[0] = (radius[0] - T(center)) * T(inverse_sigma_weight);
    return true;
  }
};

struct PosePrior {
  std::array<double, 6> center{};
  std::array<double, 6> scale{};
  double weight = 0.0;
  template <typename T>
  bool operator()(const T* pose, T* residuals) const {
    for (int i = 0; i < 6; ++i) {
      residuals[i] = (pose[i] - T(center[i])) * T(scale[i] * weight);
    }
    return true;
  }
};

struct BoundaryResidual {
  BoundaryObservation observation;
  std::array<double, 5> distortion{};
  std::array<double, 6> fixed_pose{};
  bool optimize_pose = false;

  bool operator()(double const* const* parameters, double* residuals) const {
    const double* camera = parameters[0];
    const double* pose = optimize_pose ? parameters[1] : fixed_pose.data();
    const double k1 = distortion[0], k2 = distortion[1];
    const double p1 = distortion[2], p2 = distortion[3], k3 = distortion[4];
    for (int i = 0; i < observation.points; ++i) {
      const std::size_t p = static_cast<std::size_t>(i) * 3;
      const std::array<double, 3> surface = {
          observation.surface_points[p], observation.surface_points[p + 1],
          observation.surface_points[p + 2]};
      const auto rotated = rotate_axis_angle(pose, surface);
      const double x_camera = rotated[0] + pose[3];
      const double y_camera = rotated[1] + pose[4];
      const double z_camera = rotated[2] + pose[5];
      if (!(z_camera > 1e-8)) {
        residuals[i] = 1e3;
        continue;
      }
      const double x = x_camera / z_camera;
      const double y = y_camera / z_camera;
      const double r2 = x * x + y * y;
      const double radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
      const double distorted_x = x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x);
      const double distorted_y = y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y;
      const double projected_x = camera[0] * distorted_x + camera[2];
      const double projected_y = camera[1] * distorted_y + camera[3];
      const std::size_t q = static_cast<std::size_t>(i) * 2;
      const double dx = projected_x - observation.image_points[q];
      const double dy = projected_y - observation.image_points[q + 1];
      residuals[i] = (dx * observation.normals[q] +
                      dy * observation.normals[q + 1]) * observation.weights[i];
    }
    return true;
  }
};

struct IterationRecord {
  int iteration = 0;
  double cost = 0.0;
  double seconds = 0.0;
  std::vector<double> camera;
  std::map<int, std::vector<double>> poses;
  double radius_mm = 0.0;
};

class IterationObserver final : public ceres::IterationCallback {
 public:
  IterationObserver(double* camera,
                    std::map<int, std::array<double, 6>>* poses,
                    double* radius)
      : camera_(camera), poses_(poses), radius_(radius),
        started_(std::chrono::steady_clock::now()) {}

  ceres::CallbackReturnType operator()(
      const ceres::IterationSummary& summary) override {
    IterationRecord row;
    row.iteration = summary.iteration;
    row.cost = summary.cost;
    row.seconds = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - started_).count();
    row.camera.assign(camera_, camera_ + 4);
    row.radius_mm = *radius_;
    for (const auto& [pose_id, pose] : *poses_) {
      row.poses[pose_id] = std::vector<double>(pose.begin(), pose.end());
    }
    history.push_back(std::move(row));
    return ceres::SOLVER_CONTINUE;
  }

  std::vector<IterationRecord> history;

 private:
  double* camera_;
  std::map<int, std::array<double, 6>>* poses_;
  double* radius_;
  std::chrono::steady_clock::time_point started_;
};

py::array_t<float> array_float(const py::handle& handle, const char* name,
                               int expected_dims) {
  auto value = py::array_t<float, py::array::c_style | py::array::forcecast>::ensure(handle);
  if (!value) throw std::invalid_argument(std::string(name) + " must be convertible to float32.");
  if (value.ndim() != expected_dims) {
    throw std::invalid_argument(std::string(name) + " has an unexpected number of dimensions.");
  }
  return value;
}

py::array_t<double> array_double(const py::handle& handle, const char* name,
                                 int expected_dims) {
  auto value = py::array_t<double, py::array::c_style | py::array::forcecast>::ensure(handle);
  if (!value) throw std::invalid_argument(std::string(name) + " must be convertible to float64.");
  if (value.ndim() != expected_dims) {
    throw std::invalid_argument(std::string(name) + " has an unexpected number of dimensions.");
  }
  return value;
}

template <typename T>
std::array<T, 4> array4(const py::handle& handle, const char* name) {
  auto values = py::cast<std::vector<T>>(handle);
  if (values.size() != 4) throw std::invalid_argument(std::string(name) + " must have length 4.");
  return {values[0], values[1], values[2], values[3]};
}

std::array<double, 6> array6(const py::handle& handle, const char* name) {
  auto values = py::cast<std::vector<double>>(handle);
  if (values.size() != 6) throw std::invalid_argument(std::string(name) + " must have length 6.");
  std::array<double, 6> result{};
  std::copy(values.begin(), values.end(), result.begin());
  return result;
}

py::dict optimize(py::sequence capture_rows,
                  py::sequence boundary_rows,
                  std::vector<double> initial_camera,
                  py::dict initial_poses,
                  std::vector<double> distortion_values,
                  std::vector<int> camera_size,
                  std::vector<int> render_size,
                  std::vector<int> display_size,
                  std::vector<double> display_mm,
                  double radius_mm,
                  int sampling_factor,
                  bool optimize_poses,
                  int max_iterations,
                  int num_threads,
                  py::object camera_prior_object,
                  py::object pose_prior_object,
                  py::object radius_prior_object) {
  if (initial_camera.size() != 4 || camera_size.size() != 2 || render_size.size() != 2 ||
      display_size.size() != 2 || display_mm.size() != 2 || distortion_values.size() < 4 ||
      sampling_factor < 1 || max_iterations < 1 || num_threads < 0) {
    throw std::invalid_argument("Invalid camera/display dimensions, optimizer settings, or parameter vectors.");
  }
  if (render_size[0] != camera_size[0] * sampling_factor ||
      render_size[1] != camera_size[1] * sampling_factor) {
    throw std::invalid_argument("render_size must equal camera_size times the sampling factor.");
  }
  if (distortion_values.size() == 4) distortion_values.push_back(0.0);
  std::array<double, 5> distortion{};
  std::copy_n(distortion_values.begin(), 5, distortion.begin());
  double camera[4];
  std::copy(initial_camera.begin(), initial_camera.end(), camera);
  double optimized_radius = radius_mm;
  const bool optimize_radius = !radius_prior_object.is_none();
  double radius_prior_center = radius_mm;
  double radius_prior_sigma = 1.0;
  double radius_prior_weight = 0.0;
  if (optimize_radius) {
    py::dict prior = py::cast<py::dict>(radius_prior_object);
    radius_prior_center = py::cast<double>(prior["meanMm"]);
    radius_prior_sigma = py::cast<double>(prior["sigmaMm"]);
    radius_prior_weight = py::cast<double>(prior.attr("get")("weight", 1.0));
    if (!(std::isfinite(radius_prior_center) && radius_prior_center > 0.0 &&
          std::isfinite(radius_prior_sigma) && radius_prior_sigma > 0.0 &&
          std::isfinite(radius_prior_weight) && radius_prior_weight > 0.0)) {
      throw std::invalid_argument("Radius prior mean, sigma, and weight must be positive and finite.");
    }
    if (!boundary_rows.empty()) {
      throw std::invalid_argument("Monitor radius fitting cannot currently use cached screen-boundary points.");
    }
  }
  std::map<int, std::array<double, 6>> poses;
  for (auto item : initial_poses) {
    const int pose_id = py::cast<int>(item.first);
    poses[pose_id] = array6(item.second, "initial pose");
  }

  std::vector<std::shared_ptr<Capture>> captures;
  captures.reserve(capture_rows.size());
  for (const py::handle& row_handle : capture_rows) {
    py::dict row = py::cast<py::dict>(row_handle);
    auto capture = std::make_shared<Capture>();
    capture->pose_id = py::cast<int>(row["pose"]);
    capture->camera_width = camera_size[0];
    capture->camera_height = camera_size[1];
    capture->sampling_factor = sampling_factor;
    capture->view_gain = py::cast<double>(row.attr("get")("viewGain", 1.0));
    capture->view_offset = py::cast<double>(row.attr("get")("viewOffset", 0.0));
    capture->black_code = py::cast<double>(row.attr("get")("blackCode", 0.0));
    if (row.contains("localAngleBlackShiftCoefficients")) {
      auto black = py::cast<std::vector<double>>(row["localAngleBlackShiftCoefficients"]);
      auto gain = py::cast<std::vector<double>>(row["localAngleGainDeltaCoefficients"]);
      if (black.size() != 5 || gain.size() != 5 ||
          !std::all_of(black.begin(), black.end(), [](double value) { return std::isfinite(value); }) ||
          !std::all_of(gain.begin(), gain.end(), [](double value) { return std::isfinite(value); })) {
        throw std::invalid_argument("Local-angle response coefficients must be finite five-term vectors.");
      }
      std::copy(black.begin(), black.end(), capture->local_angle_black_shift.begin());
      std::copy(gain.begin(), gain.end(), capture->local_angle_gain_delta.begin());
      capture->use_local_angle_response = true;
    }
    capture->quantize_view = py::cast<bool>(row.attr("get")("quantizeView", false));
    auto source = array_float(row["source"], "source", 2);
    capture->source_height = static_cast<int>(source.shape(0));
    capture->source_width = static_cast<int>(source.shape(1));
    capture->source = copy_array(source, "source");
    auto camera_pixels = array_float(row["cameraPixels"], "cameraPixels", 3);
    if (camera_pixels.shape(2) != 2) throw std::invalid_argument("cameraPixels must end in XY.");
    capture->blur_samples = static_cast<int>(camera_pixels.shape(0));
    capture->render_pixels = static_cast<int>(camera_pixels.shape(1));
    capture->camera_xy = copy_array(camera_pixels, "cameraPixels");
    if (row.contains("spatialResidualCoefficients")) {
      auto coefficients = py::cast<std::vector<double>>(row["spatialResidualCoefficients"]);
      if (coefficients.size() != 16 ||
          !std::all_of(coefficients.begin(), coefficients.end(),
                       [](double value) { return std::isfinite(value); })) {
        throw std::invalid_argument(
            "Output-code spatial residual coefficients must be a finite 16-term vector.");
      }
      std::copy(coefficients.begin(), coefficients.end(),
                capture->spatial_residual_coefficients.begin());
      auto spatial_pixels = array_float(row["spatialCameraPixels"],
                                        "spatialCameraPixels", 2);
      if (spatial_pixels.shape(1) != 2 ||
          spatial_pixels.shape(0) != capture->render_pixels) {
        throw std::invalid_argument(
            "spatialCameraPixels must have one base camera XY per rendered output pixel.");
      }
      capture->spatial_camera_xy = copy_array(spatial_pixels, "spatialCameraPixels");
      for (float value : capture->spatial_camera_xy) {
        if (!std::isfinite(value)) {
          throw std::invalid_argument("spatialCameraPixels must be finite.");
        }
      }
      capture->use_spatial_residual = true;
    }
    auto blur_weights = py::array_t<double, py::array::c_style | py::array::forcecast>::ensure(row["blurWeights"]);
    if (!blur_weights || blur_weights.ndim() != 1 || blur_weights.shape(0) != capture->blur_samples) {
      throw std::invalid_argument("blurWeights must match the cameraPixels sample count.");
    }
    capture->blur_weights = copy_array(blur_weights, "blurWeights");
    capture->prior_pixels = py::cast<int>(row.attr("get")(
        "priorPixels", capture->render_pixels));
    if (row.contains("observationFrames")) {
      auto observations = array_double(row["observationFrames"],
                                       "observationFrames", 2);
      if (capture->render_pixels % 9 != 0 ||
          observations.shape(1) != capture->render_pixels / 9 ||
          observations.shape(0) < 1) {
        throw std::invalid_argument(
            "GGD observations must be frames by pixels with nine render samples per pixel.");
      }
      capture->pixels = static_cast<int>(observations.shape(1));
      capture->observation_frames = static_cast<int>(observations.shape(0));
      capture->observation_frames_data = copy_array(observations, "observationFrames");
      for (double value : capture->observation_frames_data) {
        if (value > 0.0 && value < 255.0) ++capture->likelihood_observations;
      }
      auto noise_table = array_double(row["noiseTable"], "noiseTable", 4);
      if (noise_table.shape(0) < 1 || noise_table.shape(1) != 3 ||
          noise_table.shape(2) != 3 || noise_table.shape(3) != 3) {
        throw std::invalid_argument("GGD noiseTable must have [intensity,3,3,3] shape.");
      }
      capture->noise_intensity_bins = static_cast<int>(noise_table.shape(0));
      capture->noise_table = copy_array(noise_table, "noiseTable");
      auto gradient_edges = py::cast<std::vector<double>>(row["gradientEdges"]);
      if (gradient_edges.size() != 2 || !std::isfinite(gradient_edges[0]) ||
          !std::isfinite(gradient_edges[1]) || gradient_edges[0] >= gradient_edges[1]) {
        throw std::invalid_argument("GGD gradientEdges must be two increasing finite values.");
      }
      capture->noise_gradient_edge_low = gradient_edges[0];
      capture->noise_gradient_edge_high = gradient_edges[1];
    } else {
      capture->pixels = capture->render_pixels;
      auto measurement = py::array_t<double, py::array::c_style | py::array::forcecast>::ensure(row["measurement"]);
      if (!measurement || measurement.ndim() != 1 || measurement.shape(0) != capture->pixels) {
        throw std::invalid_argument("measurement must match selected camera pixels.");
      }
      capture->measurement = copy_array(measurement, "measurement");
    }
    if (row.contains("cameraGain") && !row["cameraGain"].is_none()) {
      auto camera_gain = array_float(row["cameraGain"], "cameraGain", 2);
      capture->gain_height = static_cast<int>(camera_gain.shape(0));
      capture->gain_width = static_cast<int>(camera_gain.shape(1));
      capture->camera_gain = copy_array(camera_gain, "cameraGain");
    }
    if (capture->blur_samples < 1 || capture->pixels < 1 ||
        capture->prior_pixels < 1 ||
        capture->source.size() != static_cast<std::size_t>(capture->source_width * capture->source_height)) {
      throw std::invalid_argument("Capture arrays have invalid dimensions.");
    }
    if (poses.find(capture->pose_id) == poses.end()) {
      throw std::invalid_argument("A capture references an unknown pose.");
    }
    captures.push_back(std::move(capture));
  }
  if (captures.empty()) throw std::invalid_argument("At least one capture is required.");
  if (num_threads == 0) {
    num_threads = static_cast<int>(std::min(
        std::max(1u, std::thread::hardware_concurrency()),
        static_cast<unsigned int>(captures.size())));
  }

  ceres::Problem problem;
  for (const auto& capture : captures) {
    auto* functor = new CaptureResidual{
        capture, distortion, display_mm[0], display_mm[1], radius_mm,
        sampling_factor, poses[capture->pose_id], optimize_poses,
        optimize_radius};
    ceres::NumericDiffOptions numeric_diff_options;
    // View-response quantization and bilinear sampling produce piecewise-flat
    // residuals; a larger finite-difference step gives Ceres a useful slope.
    numeric_diff_options.relative_step_size = 1e-4;
    auto* cost = new ceres::DynamicNumericDiffCostFunction<CaptureResidual, ceres::FORWARD>(
        functor, ceres::TAKE_OWNERSHIP, numeric_diff_options);
    cost->AddParameterBlock(4);
    if (optimize_poses) cost->AddParameterBlock(6);
    if (optimize_radius) cost->AddParameterBlock(1);
    cost->SetNumResiduals(capture->pixels *
                          std::max(capture->observation_frames, 1));
    if (optimize_poses) {
      if (optimize_radius) {
        problem.AddResidualBlock(cost, nullptr, camera, poses[capture->pose_id].data(),
                                 &optimized_radius);
      } else {
        problem.AddResidualBlock(cost, nullptr, camera, poses[capture->pose_id].data());
      }
    } else {
      if (optimize_radius) {
        problem.AddResidualBlock(cost, nullptr, camera, &optimized_radius);
      } else {
        problem.AddResidualBlock(cost, nullptr, camera);
      }
    }
  }

  for (const py::handle& row_handle : boundary_rows) {
    py::dict row = py::cast<py::dict>(row_handle);
    BoundaryObservation observation;
    observation.pose_id = py::cast<int>(row["pose"]);
    auto surface_points = array_double(row["surfacePoints"], "boundary surfacePoints", 2);
    auto image_points = array_double(row["imagePoints"], "boundary imagePoints", 2);
    auto normals = array_double(row["normals"], "boundary normals", 2);
    auto weights = array_double(row["weights"], "boundary weights", 1);
    observation.points = static_cast<int>(surface_points.shape(0));
    if (surface_points.shape(1) != 3 || image_points.shape(0) != observation.points ||
        image_points.shape(1) != 2 || normals.shape(0) != observation.points ||
        normals.shape(1) != 2 || weights.shape(0) != observation.points ||
        observation.points < 1) {
      throw std::invalid_argument("Boundary arrays must have matching Nx3/Nx2/N vectors.");
    }
    observation.surface_points = copy_array(surface_points, "boundary surfacePoints");
    observation.image_points = copy_array(image_points, "boundary imagePoints");
    observation.normals = copy_array(normals, "boundary normals");
    observation.weights = copy_array(weights, "boundary weights");
    auto pose = poses.find(observation.pose_id);
    if (pose == poses.end()) {
      throw std::invalid_argument("A boundary observation references an unknown pose.");
    }
    auto* functor = new BoundaryResidual{
        observation, distortion, pose->second, optimize_poses};
    ceres::NumericDiffOptions numeric_diff_options;
    numeric_diff_options.relative_step_size = 1e-4;
    auto* cost = new ceres::DynamicNumericDiffCostFunction<BoundaryResidual, ceres::FORWARD>(
        functor, ceres::TAKE_OWNERSHIP, numeric_diff_options);
    cost->AddParameterBlock(4);
    if (optimize_poses) cost->AddParameterBlock(6);
    cost->SetNumResiduals(observation.points);
    if (optimize_poses) {
      problem.AddResidualBlock(cost, nullptr, camera, pose->second.data());
    } else {
      problem.AddResidualBlock(cost, nullptr, camera);
    }
  }

  if (!camera_prior_object.is_none()) {
    py::dict prior = py::cast<py::dict>(camera_prior_object);
    auto center = array4<double>(prior["center"], "camera prior center");
    auto sigma = array4<double>(prior["sigma"], "camera prior sigma");
    const double weight = py::cast<double>(prior.attr("get")("weight", 1.0));
    CameraPrior* functor = new CameraPrior();
    functor->center = center;
    functor->weight = weight;
    for (int i = 0; i < 4; ++i) {
      if (!(sigma[i] > 0.0)) throw std::invalid_argument("Camera prior sigmas must be positive.");
      functor->scale[i] = 1.0 / sigma[i];
    }
    problem.AddResidualBlock(new ceres::AutoDiffCostFunction<CameraPrior, 4, 4>(functor),
                             nullptr, camera);
  }
  if (optimize_poses && !pose_prior_object.is_none()) {
    py::dict prior = py::cast<py::dict>(pose_prior_object);
    auto sigma = array6(prior["sigma"], "pose prior sigma");
    const double weight = py::cast<double>(prior.attr("get")("weight", 1.0));
    const double image_count = [&captures]() {
      double count = 0.0;
      for (const auto& capture : captures) count += capture->prior_pixels;
      return count;
    }();
    const double scale = weight * std::sqrt(image_count /
        std::max(6.0 * static_cast<double>(poses.size()), 1.0));
    for (auto& [pose_id, pose] : poses) {
      PosePrior* functor = new PosePrior();
      functor->center = array6(prior["centers"].cast<py::dict>()[py::int_(pose_id)],
                               "pose prior center");
      functor->weight = scale;
      for (int i = 0; i < 6; ++i) {
        if (!(sigma[i] > 0.0)) throw std::invalid_argument("Pose prior sigmas must be positive.");
        functor->scale[i] = 1.0 / sigma[i];
      }
      problem.AddResidualBlock(new ceres::AutoDiffCostFunction<PosePrior, 6, 6>(functor),
                               nullptr, pose.data());
    }
  }

  if (optimize_radius) {
    const double image_count = [&captures]() {
      double count = 0.0;
      for (const auto& capture : captures) count += capture->prior_pixels;
      return count;
    }();
    RadiusPrior* functor = new RadiusPrior();
    functor->center = radius_prior_center;
    functor->inverse_sigma_weight = radius_prior_weight *
        std::sqrt(std::max(image_count, 1.0)) / radius_prior_sigma;
    problem.AddResidualBlock(
        new ceres::AutoDiffCostFunction<RadiusPrior, 1, 1>(functor), nullptr,
        &optimized_radius);
    const double minimum_radius = display_mm[0] / 3.14159265358979323846 + 1e-3;
    if (!(optimized_radius > minimum_radius)) {
      throw std::invalid_argument("Initial monitor radius must exceed screen width / pi.");
    }
    problem.SetParameterLowerBound(&optimized_radius, 0, minimum_radius);
    problem.SetParameterUpperBound(&optimized_radius, 0, 20000.0);
  }

  const double max_camera = 10.0 * std::max(camera_size[0], camera_size[1]);
  problem.SetParameterLowerBound(camera, 0, 1e-3);
  problem.SetParameterLowerBound(camera, 1, 1e-3);
  problem.SetParameterLowerBound(camera, 2, -camera_size[0]);
  problem.SetParameterLowerBound(camera, 3, -camera_size[1]);
  problem.SetParameterUpperBound(camera, 0, max_camera);
  problem.SetParameterUpperBound(camera, 1, max_camera);
  problem.SetParameterUpperBound(camera, 2, 2.0 * camera_size[0]);
  problem.SetParameterUpperBound(camera, 3, 2.0 * camera_size[1]);
  ceres::Solver::Options options;
  options.max_num_iterations = max_iterations;
  options.num_threads = num_threads;
  options.minimizer_progress_to_stdout = false;
  options.logging_type = ceres::SILENT;
  options.linear_solver_type = optimize_poses ? ceres::DENSE_SCHUR : ceres::DENSE_QR;
  options.function_tolerance = 1e-7;
  options.gradient_tolerance = 1e-7;
  options.parameter_tolerance = 1e-7;
  options.update_state_every_iteration = true;
  IterationObserver iteration_observer(camera, &poses, &optimized_radius);
  options.callbacks.push_back(&iteration_observer);
  ceres::Solver::Summary summary;
  {
    py::gil_scoped_release release;
    ceres::Solve(options, &problem, &summary);
  }

  py::dict result;
  result["cameraParameters"] = std::vector<double>(camera, camera + 4);
  result["radiusMm"] = optimized_radius;
  py::dict fitted_poses;
  for (const auto& [pose_id, pose] : poses) {
    fitted_poses[py::int_(pose_id)] = std::vector<double>(pose.begin(), pose.end());
  }
  result["poses"] = fitted_poses;
  result["usable"] = summary.IsSolutionUsable();
  result["termination"] = ceres::TerminationTypeToString(summary.termination_type);
  result["message"] = summary.BriefReport();
  result["initialCost"] = summary.initial_cost;
  result["finalCost"] = summary.final_cost;
  result["iterations"] = summary.iterations.size();
  result["numResidualEvaluations"] = summary.num_residual_evaluations;
  result["numJacobianEvaluations"] = summary.num_jacobian_evaluations;
  result["numThreads"] = num_threads;
  int likelihood_observations = 0;
  for (const auto& capture : captures) {
    likelihood_observations += capture->likelihood_observations;
  }
  result["numLikelihoodObservations"] = likelihood_observations;
  py::list iteration_history;
  for (const auto& row : iteration_observer.history) {
    py::dict item;
    item["iteration"] = row.iteration;
    item["cost"] = row.cost;
    item["seconds"] = row.seconds;
    item["cameraParameters"] = row.camera;
    item["radiusMm"] = row.radius_mm;
    py::dict row_poses;
    for (const auto& [pose_id, pose] : row.poses) {
      row_poses[py::int_(pose_id)] = pose;
    }
    item["poses"] = row_poses;
    iteration_history.append(item);
  }
  result["iterationHistory"] = iteration_history;
  return result;
}

}  // namespace

PYBIND11_MODULE(_monitor_direct_cpp, module) {
  module.doc() = "C++ Ceres core for curved-monitor direct image alignment.";
  module.def("quantized_ggd_nll", &quantized_ggd_nll_array,
             py::arg("residuals"), py::arg("mu"), py::arg("alpha"), py::arg("beta"),
             py::arg("quantization_step") = 1.0);
  module.def("noise_model_parameters", &noise_model_parameters_array,
             py::arg("features"), py::arg("table"), py::arg("gradient_edges"));
  module.def("optimize", &optimize,
             py::arg("captures"), py::arg("boundary_observations"),
             py::arg("initial_camera"), py::arg("initial_poses"),
             py::arg("distortion"), py::arg("camera_size"), py::arg("render_size"),
             py::arg("display_size"), py::arg("display_mm"), py::arg("radius_mm"),
             py::arg("sampling_factor"), py::arg("optimize_poses"),
             py::arg("max_iterations") = 20, py::arg("num_threads") = 0,
             py::arg("camera_prior") = py::none(), py::arg("pose_prior") = py::none(),
             py::arg("radius_prior") = py::none());
}
