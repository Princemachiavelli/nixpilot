// Standalone SNPE 2.13.4 Hexagon v65 CDSP benchmark & parity runner for dmonitoring backbone.
// Usage: dm_snpe2_bench <model.dlc> <inputs_f32.bin> <num_frames> <outputs_f32.bin> [dsp|dsp_fallback|cpu]
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <memory>
#include <numeric>
#include <stdexcept>
#include <string>
#include <vector>

#include "DlContainer/IDlContainer.hpp"
#include "DlSystem/DlError.hpp"
#include "DlSystem/IUserBufferFactory.hpp"
#include "DlSystem/RuntimeList.hpp"
#include "SNPE/SNPE.hpp"
#include "SNPE/SNPEBuilder.hpp"
#include "SNPE/SNPEFactory.hpp"

namespace ds = zdl::DlSystem;

struct UBuf {
  std::vector<float> data;
  std::unique_ptr<ds::IUserBuffer> handle;

  UBuf(zdl::SNPE::SNPE &net, const char *name, ds::UserBufferMap &map) {
    auto attrs = net.getInputOutputBufferAttributes(name);
    if (!attrs) throw std::runtime_error(std::string("Missing buffer attrs: ") + name);
    auto dims = (*attrs)->getDims();
    std::vector<size_t> strides(dims.rank());
    size_t elems = 1;
    for (size_t i = dims.rank(); i > 0; --i) {
      strides[i - 1] = elems * sizeof(float);
      elems *= dims[i - 1];
    }
    data.resize(elems, 0.0f);
    ds::UserBufferEncodingFloat enc;
    handle = zdl::SNPE::SNPEFactory::getUserBufferFactory().createUserBuffer(
        data.data(), elems * sizeof(float), strides, &enc);
    if (!handle) throw std::runtime_error(std::string("createUserBuffer failed: ") + name);
    map.add(name, handle.get());
  }
};

int main(int argc, char **argv) try {
  if (argc < 5) {
    std::cerr << "usage: " << argv[0] << " <model.dlc> <inputs_f32.bin> <num_frames> <outputs_f32.bin> [dsp|dsp_fallback|cpu]\n";
    return 2;
  }
  const char *dlc_path = argv[1];
  const char *in_path = argv[2];
  const int n_frames = std::atoi(argv[3]);
  const char *out_path = argv[4];
  std::string mode = (argc >= 6) ? argv[5] : "dsp";

  ds::Runtime_t rt = (mode == "cpu") ? ds::Runtime_t::CPU : ds::Runtime_t::DSP;
  bool fallback = (mode == "dsp_fallback");

  if (std::getenv("SNPE_LOG_DIR")) {
    zdl::SNPE::SNPEFactory::initializeLogging(ds::LogLevel_t::LOG_VERBOSE, std::getenv("SNPE_LOG_DIR"));
  }
  std::cout << "SNPE lib version: " << zdl::SNPE::SNPEFactory::getLibraryVersion().toString() << "\n";
  bool avail_unsigned = zdl::SNPE::SNPEFactory::isRuntimeAvailable(rt, ds::RuntimeCheckOption_t::UNSIGNEDPD_CHECK);
  bool avail_normal = zdl::SNPE::SNPEFactory::isRuntimeAvailable(rt, ds::RuntimeCheckOption_t::NORMAL_CHECK);
  std::cout << "Runtime (" << mode << ") available: unsignedPD=" << avail_unsigned << " normalPD=" << avail_normal << "\n";

  auto t_open0 = std::chrono::steady_clock::now();
  auto container = zdl::DlContainer::IDlContainer::open(dlc_path);
  if (!container) throw std::runtime_error(std::string("open DLC failed: ") + ds::getLastErrorString());

  ds::RuntimeList rt_list;
  rt_list.add(rt);
  if (fallback) rt_list.add(ds::Runtime_t::CPU);

  zdl::SNPE::SNPEBuilder builder(container.get());
  builder.setRuntimeProcessorOrder(rt_list)
         .setPerformanceProfile(ds::PerformanceProfile_t::BURST)
         .setUseUserSuppliedBuffers(true);

  auto net = builder.build();
  if (!net) throw std::runtime_error(std::string("SNPEBuilder::build failed: ") + ds::getLastErrorString());
  auto t_open1 = std::chrono::steady_clock::now();
  double init_ms = std::chrono::duration<double, std::milli>(t_open1 - t_open0).count();
  std::cout << "Network built in " << init_ms << " ms\n";

  auto in_names = net->getInputTensorNames();
  auto out_names = net->getOutputTensorNames();
  if (!in_names || !out_names || (*in_names).size() != 1 || (*out_names).size() != 1)
    throw std::runtime_error("Expected 1 input and 1 output tensor");
  const char *in_name = (*in_names).at(0);
  const char *out_name = (*out_names).at(0);

  ds::UserBufferMap in_map, out_map;
  UBuf in_buf(*net, in_name, in_map);
  UBuf out_buf(*net, out_name, out_map);
  std::cout << "Input  '" << in_name << "': " << in_buf.data.size() << " floats\n";
  std::cout << "Output '" << out_name << "': " << out_buf.data.size() << " floats\n";

  std::ifstream fin(in_path, std::ios::binary);
  if (!fin) throw std::runtime_error("Cannot open input file");
  std::ofstream fout(out_path, std::ios::binary);
  if (!fout) throw std::runtime_error("Cannot open output file");

  // Read frame 0 for 3 warmup iterations
  fin.read(reinterpret_cast<char *>(in_buf.data.data()), in_buf.data.size() * sizeof(float));
  if (!fin) throw std::runtime_error("Short read on frame 0");
  for (int w = 0; w < 3; ++w) {
    if (!net->execute(in_map, out_map))
      throw std::runtime_error(std::string("Warmup execute failed: ") + ds::getLastErrorString());
  }
  fin.seekg(0, std::ios::beg);

  std::vector<double> times_ms;
  times_ms.reserve(n_frames);
  for (int i = 0; i < n_frames; ++i) {
    fin.read(reinterpret_cast<char *>(in_buf.data.data()), in_buf.data.size() * sizeof(float));
    if (!fin) throw std::runtime_error("Short read on frame " + std::to_string(i));
    auto t0 = std::chrono::steady_clock::now();
    if (!net->execute(in_map, out_map))
      throw std::runtime_error(std::string("execute failed: ") + ds::getLastErrorString());
    auto t1 = std::chrono::steady_clock::now();
    times_ms.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
    fout.write(reinterpret_cast<const char *>(out_buf.data.data()), out_buf.data.size() * sizeof(float));
  }
  fout.flush();

  std::vector<double> sorted = times_ms;
  std::sort(sorted.begin(), sorted.end());
  double mean = std::accumulate(sorted.begin(), sorted.end(), 0.0) / sorted.size();
  double p50 = sorted[sorted.size() / 2];
  double p95 = sorted[std::min(sorted.size() - 1, (size_t)(sorted.size() * 0.95))];
  std::printf("Exec (%s, %d frames): min=%.2f ms  p50=%.2f ms  mean=%.2f ms  p95=%.2f ms  max=%.2f ms\n",
              mode.c_str(), n_frames, sorted.front(), p50, mean, p95, sorted.back());
  return 0;
} catch (const std::exception &e) {
  std::cerr << "ERROR: " << e.what() << "\n";
  return 1;
}
