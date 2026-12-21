// SPDX-License-Identifier: MIT
// The NPU of Qualcomm phones (Hexagon HTP) for plinius-tflite: a TensorFlow Lite delegate of our own
// that turns the operations it knows into a QNN graph and runs it with the vendor's QNN HTP backend
// (/vendor/lib64/libQnnHtp.so, through libhybris). The graph itself runs on the DSP (FastRPC,
// /dev/adsprpc-smd); the libraries for the DSP side come from the vendor too.
#ifndef PLINIUS_TFLITE_QNN_H
#define PLINIUS_TFLITE_QNN_H

#include <string>

#include "tensorflow/lite/core/c/common.h"

namespace pltfl_qnn {

// Whether the vendor's QNN HTP backend loads and opens the NPU in this process; *error says why not
bool available (std::string *error);

// A delegate for the NPU, nullptr (and *error) without one. allow_fp16: float models may run in
// float16. Free it with destroy() after the interpreter that uses it.
TfLiteDelegate *create (bool allow_fp16, std::string *error);
void destroy (TfLiteDelegate *delegate);

} // namespace pltfl_qnn

#endif
