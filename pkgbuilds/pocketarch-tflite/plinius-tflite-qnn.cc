// SPDX-License-Identifier: MIT
// plinius-tflite-qnn: see plinius-tflite-qnn.h.
//
// Each partition TFLite hands over becomes one QNN graph in a context of its own. TFLite tensors map
// one to one onto QNN tensors (NHWC in both): the partition's inputs are written by us before each
// run, its outputs read after it, constants are static, the rest stays on the NPU. Quantization
// carries over as is: TFLite's zero point is QNN's offset with the sign turned. Where the layouts
// differ (the weights of Conv2d) the static data is rearranged once. A fused activation becomes an
// operation of its own behind the one it was fused into.
//
// Float models run on the HTP only in float16 (QNN's precision option, with allow_fp16), and only
// where the HTP has float16: the Edge 50 Ultra's (SM8635, QNN 2.20) refuses the option, takes
// float16 tensors but computes zeros, and runs float32 on the DSP's scalar path at a fraction of a
// frame per second. There float operations stay with TFLite; quantized ones run on the HTP.
//
// While a graph of ours exists the process holds a performance vote for the NPU (no clock scaling,
// no sleep), as Qualcomm's tools do; it ends with the last graph.
#include "plinius-tflite-qnn.h"

#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <vector>

#include <dlfcn.h>
#include <hybris/common/dlfcn.h>

#include "tensorflow/lite/builtin_ops.h"
#include "tensorflow/lite/core/c/builtin_op_data.h"
#include "tensorflow/lite/delegates/utils/simple_delegate.h"

#include "HTP/QnnHtpCommon.h"
#include "HTP/QnnHtpDevice.h"
#include "HTP/QnnHtpGraph.h"
#include "QnnInterface.h"

namespace pltfl_qnn {
namespace {

const char kPackage[] = "qti.aisw";

// The DSP looks for its half of the libraries (the skel) in these directories
const char kDspLibraryPath[] = "/vendor/lib/rfsa/adsp;/vendor/dsp/cdsp;/vendor/dsp";

// Set while asking the backend something whose "no" it logs as an error
bool log_quiet = false;

void
log_callback (const char *format, QnnLog_Level_t level, uint64_t, va_list args)
{
	if (log_quiet)
		return;
	fprintf (stderr, "plinius-tflite: qnn[%d] ", (int) level);
	vfprintf (stderr, format, args);
	fputc ('\n', stderr);
}

// The backend, loaded once per process and never unloaded (like the NNAPI support library)
struct Runtime {
	std::once_flag once;
	const QNN_INTERFACE_VER_TYPE *qnn = nullptr;
	Qnn_LogHandle_t log = nullptr;
	Qnn_BackendHandle_t backend = nullptr;
	Qnn_DeviceHandle_t device = nullptr;
	QnnHtpDevice_PerfInfrastructure_t perf = {};
	bool has_perf = false;
	bool fp16 = false;  // the HTP computes float (in float16)
	std::string error;

	std::mutex vote_mutex;
	int votes = 0;
	uint32_t power_id = 0;
} runtime;

// The graph option for float in float16; the configuration lists point into these statics
const QnnGraph_Config_t **
fp16_config ()
{
	static QnnHtpGraph_CustomConfig_t precision;
	static QnnGraph_Config_t config = QNN_GRAPH_CONFIG_INIT;
	static const QnnGraph_Config_t *list[] = { &config, nullptr };

	precision.option = QNN_HTP_GRAPH_CONFIG_OPTION_PRECISION;
	precision.precision = QNN_PRECISION_FLOAT16;
	config.option = QNN_GRAPH_CONFIG_OPTION_CUSTOM;
	config.customConfig = &precision;
	return list;
}

// Whether the HTP takes float graphs: a graph with the float16 option is refused where it has none
bool
probe_fp16 (const QNN_INTERFACE_VER_TYPE *qnn)
{
	Qnn_ContextHandle_t context = nullptr;
	Qnn_GraphHandle_t graph = nullptr;
	bool ok;

	if (qnn->contextCreate (runtime.backend, runtime.device, nullptr, &context) != QNN_SUCCESS)
		return false;
	ok = qnn->graphCreate (context, "plinius-fp16-probe", fp16_config (), &graph) == QNN_SUCCESS;
	qnn->contextFree (context, nullptr);
	return ok;
}

void
load_runtime ()
{
	const char *name = getenv ("PLTFL_QNN_LIBRARY");
	const char *level = getenv ("PLTFL_QNN_LOG");
	typedef Qnn_ErrorHandle_t (*GetProviders) (const QnnInterface_t ***, uint32_t *);
	const QnnInterface_t **providers = nullptr;
	uint32_t count = 0;
	QnnDevice_Infrastructure_t infrastructure = nullptr;
	GetProviders get;
	void *lib;

	setenv ("ADSP_LIBRARY_PATH", kDspLibraryPath, 0);
	if (!name)
		name = "libQnnHtp.so";
	lib = hybris_dlopen (name, RTLD_NOW);
	if (!lib && !strchr (name, '/'))
		lib = hybris_dlopen ((std::string ("/vendor/lib64/") + name).c_str (), RTLD_NOW);
	if (!lib) {
		const char *message = hybris_dlerror ();
		runtime.error = std::string ("cannot load ") + name + ": " + (message ? message : "?");
		return;
	}
	get = (GetProviders) hybris_dlsym (lib, "QnnInterface_getProviders");
	if (!get || get (&providers, &count) != QNN_SUCCESS || count == 0) {
		runtime.error = std::string (name) + " offers no QNN interface";
		return;
	}
	for (uint32_t i = 0; i < count && !runtime.qnn; i++)
		if (providers[i]->backendId == QNN_BACKEND_ID_HTP &&
		    providers[i]->apiVersion.coreApiVersion.major == QNN_API_VERSION_MAJOR)
			runtime.qnn = &providers[i]->QNN_INTERFACE_VER_NAME;
	if (!runtime.qnn) {
		runtime.error = std::string (name) + " has no HTP backend of QNN API 2";
		return;
	}
	const QNN_INTERFACE_VER_TYPE *qnn = runtime.qnn;
	if (qnn->logCreate (log_callback, level ? (QnnLog_Level_t) atoi (level) : QNN_LOG_LEVEL_ERROR,
			    &runtime.log) != QNN_SUCCESS)
		runtime.log = nullptr;
	if (qnn->backendCreate (runtime.log, nullptr, &runtime.backend) != QNN_SUCCESS) {
		runtime.error = "the QNN HTP backend does not start";
		runtime.qnn = nullptr;
		return;
	}
	// Opens the DSP: this is where a phone without FastRPC fails
	if (qnn->deviceCreate (runtime.log, nullptr, &runtime.device) != QNN_SUCCESS) {
		runtime.error = "the NPU cannot be opened (FastRPC)";
		runtime.qnn = nullptr;
		return;
	}
	if (qnn->deviceGetInfrastructure (&infrastructure) == QNN_SUCCESS && infrastructure) {
		const QnnHtpDevice_Infrastructure_t *htp =
			reinterpret_cast<const QnnHtpDevice_Infrastructure_t *> (infrastructure);
		if (htp->infraType == QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF) {
			runtime.perf = htp->perfInfra;
			runtime.has_perf = true;
		}
	}
	// The backend reports the refusal as an error; it is an answer here
	log_quiet = !level;
	runtime.fp16 = probe_fp16 (qnn);
	log_quiet = false;
}

const QNN_INTERFACE_VER_TYPE *
get_runtime (std::string *error)
{
	std::call_once (runtime.once, load_runtime);
	if (!runtime.qnn && error)
		*error = runtime.error;
	return runtime.qnn;
}

// The performance vote: full clock and no sleep for the NPU while a graph of ours exists
void
vote (bool up)
{
	std::lock_guard<std::mutex> lock (runtime.vote_mutex);

	if (!runtime.has_perf)
		return;
	if (!up) {
		if (--runtime.votes == 0)
			runtime.perf.destroyPowerConfigId (runtime.power_id);
		return;
	}
	if (runtime.votes++ > 0)
		return;
	if (runtime.perf.createPowerConfigId (0, 0, &runtime.power_id) != QNN_SUCCESS) {
		runtime.has_perf = false;
		return;
	}
	QnnHtpPerfInfrastructure_PowerConfig_t config;
	memset (&config, 0, sizeof config);
	config.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
	QnnHtpPerfInfrastructure_DcvsV3_t *dcvs = &config.dcvsV3Config;
	dcvs->contextId = runtime.power_id;
	dcvs->setDcvsEnable = 1;
	dcvs->dcvsEnable = 0;
	dcvs->powerMode = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
	dcvs->setSleepLatency = 1;
	dcvs->sleepLatency = 40;  // microseconds
	dcvs->setSleepDisable = 1;
	dcvs->sleepDisable = 1;
	dcvs->setBusParams = 1;
	dcvs->busVoltageCornerMin = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	dcvs->busVoltageCornerTarget = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	dcvs->busVoltageCornerMax = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	dcvs->setCoreParams = 1;
	dcvs->coreVoltageCornerMin = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	dcvs->coreVoltageCornerTarget = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	dcvs->coreVoltageCornerMax = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
	const QnnHtpPerfInfrastructure_PowerConfig_t *list[] = { &config, nullptr };
	if (runtime.perf.setPowerConfig (runtime.power_id, list) != QNN_SUCCESS)
		fprintf (stderr, "plinius-tflite: the NPU keeps its clock scaling\n");
}

// ---- What the NPU takes ----

bool
is_constant (const TfLiteTensor &tensor)
{
	return tensor.allocation_type == kTfLiteMmapRo && tensor.data.raw;
}

const TfLiteAffineQuantization *
affine (const TfLiteTensor &tensor)
{
	if (tensor.quantization.type != kTfLiteAffineQuantization || !tensor.quantization.params)
		return nullptr;
	const TfLiteAffineQuantization *q =
		static_cast<const TfLiteAffineQuantization *> (tensor.quantization.params);
	return q->scale && q->scale->size > 0 ? q : nullptr;
}

// Types we can hand over: float32, and 8-bit (and 32-bit bias) with affine quantization
bool
tensor_supported (const TfLiteTensor &tensor)
{
	if (!tensor.dims || tensor.dims->size > 5)
		return false;
	if (tensor.dims_signature)
		for (int i = 0; i < tensor.dims_signature->size; i++)
			if (tensor.dims_signature->data[i] < 0)
				return false;
	switch (tensor.type) {
	case kTfLiteFloat32:
		return true;
	case kTfLiteInt8:
	case kTfLiteUInt8:
		return affine (tensor) != nullptr;
	case kTfLiteInt32:
		return true;
	default:
		return false;
	}
}

bool
activation_supported (TfLiteFusedActivation activation)
{
	return activation != kTfLiteActSignBit;
}

const TfLiteTensor *
input (TfLiteContext *context, const TfLiteNode *node, int i)
{
	if (i >= node->inputs->size || node->inputs->data[i] < 0)
		return nullptr;
	return &context->tensors[node->inputs->data[i]];
}

bool
quantized (const TfLiteTensor *tensor)
{
	return tensor && (tensor->type == kTfLiteInt8 || tensor->type == kTfLiteUInt8);
}

bool
node_supported (TfLiteContext *context, const TfLiteNode *node, int code, bool allow_fp16)
{
	const TfLiteTensor *in = input (context, node, 0), *weights = input (context, node, 1);

	for (int i = 0; i < node->inputs->size + node->outputs->size; i++) {
		int index = i < node->inputs->size ? node->inputs->data[i] :
						     node->outputs->data[i - node->inputs->size];
		if (index < 0)
			continue;
		const TfLiteTensor &t = context->tensors[index];
		if (!tensor_supported (t) || (t.type == kTfLiteFloat32 && !(allow_fp16 && runtime.fp16)))
			return false;
	}
	if (!in || node->outputs->size != 1)
		return false;
	const TfLiteTensor &out = context->tensors[node->outputs->data[0]];
	// Activations are float32 or 8 bit; int32 only as bias, shape or constant parameter
	if (in->type == kTfLiteInt32 || out.type == kTfLiteInt32)
		return false;

	switch (code) {
	case kTfLiteBuiltinConv2d: {
		const auto *p = static_cast<const TfLiteConvParams *> (node->builtin_data);
		return weights && is_constant (*weights) && weights->dims->size == 4 &&
		       in->dims->size == 4 && quantized (in) == quantized (weights) &&
		       activation_supported (p->activation);
	}
	case kTfLiteBuiltinDepthwiseConv2d: {
		const auto *p = static_cast<const TfLiteDepthwiseConvParams *> (node->builtin_data);
		return weights && is_constant (*weights) && weights->dims->size == 4 &&
		       in->dims->size == 4 && quantized (in) == quantized (weights) &&
		       activation_supported (p->activation);
	}
	case kTfLiteBuiltinFullyConnected: {
		const auto *p = static_cast<const TfLiteFullyConnectedParams *> (node->builtin_data);
		return weights && weights->dims->size == 2 && quantized (in) == quantized (weights) &&
		       p->weights_format == kTfLiteFullyConnectedWeightsFormatDefault &&
		       (!p->keep_num_dims || in->dims->size <= 2) && out.dims->size == 2 &&
		       activation_supported (p->activation);
	}
	case kTfLiteBuiltinAveragePool2d:
	case kTfLiteBuiltinMaxPool2d:
		return in->dims->size == 4 &&
		       activation_supported (
			       static_cast<const TfLitePoolParams *> (node->builtin_data)->activation);
	case kTfLiteBuiltinAdd:
	case kTfLiteBuiltinMul:
	case kTfLiteBuiltinSub: {
		const TfLiteTensor *other = input (context, node, 1);
		TfLiteFusedActivation activation =
			code == kTfLiteBuiltinMul ?
				static_cast<const TfLiteMulParams *> (node->builtin_data)->activation :
			code == kTfLiteBuiltinAdd ?
				static_cast<const TfLiteAddParams *> (node->builtin_data)->activation :
				static_cast<const TfLiteSubParams *> (node->builtin_data)->activation;
		return other && other->type == in->type && activation_supported (activation);
	}
	case kTfLiteBuiltinConcatenation: {
		for (int i = 0; i < node->inputs->size; i++)
			if (context->tensors[node->inputs->data[i]].type != in->type)
				return false;
		return activation_supported (
			static_cast<const TfLiteConcatenationParams *> (node->builtin_data)->activation);
	}
	case kTfLiteBuiltinSoftmax:
	case kTfLiteBuiltinReshape:
	case kTfLiteBuiltinLogistic:
	case kTfLiteBuiltinTanh:
	case kTfLiteBuiltinRelu:
	case kTfLiteBuiltinRelu6:
	case kTfLiteBuiltinHardSwish:
		return true;
	case kTfLiteBuiltinResizeNearestNeighbor:
		return in->dims->size == 4;
	case kTfLiteBuiltinQuantize:
		return quantized (&out);
	case kTfLiteBuiltinDequantize:
		return quantized (in) && out.type == kTfLiteFloat32;
	case kTfLiteBuiltinPrelu:
		return weights && is_constant (*weights) && weights->type == in->type;
	case kTfLiteBuiltinPad:
		// Quantized padding would need the padding value in the quantized domain
		return !quantized (in) && weights && is_constant (*weights) && node->inputs->size == 2;
	case kTfLiteBuiltinTranspose:
	case kTfLiteBuiltinMean:
		return weights && is_constant (*weights);
	default:
		return false;
	}
}

// ---- One partition: a QNN graph ----

class Kernel : public tflite::SimpleDelegateKernelInterface {
public:
	Kernel () = default;

	~Kernel () override
	{
		if (context_)
			runtime.qnn->contextFree (context_, nullptr);
		if (voted_)
			vote (false);
	}

	TfLiteStatus Init (TfLiteContext *context, const TfLiteDelegateParams *params) override;

	TfLiteStatus Prepare (TfLiteContext *, TfLiteNode *) override
	{
		return kTfLiteOk;
	}

	TfLiteStatus Eval (TfLiteContext *context, TfLiteNode *) override
	{
		for (size_t i = 0; i < inputs_.size (); i++)
			attach (context->tensors[input_index_[i]], inputs_[i]);
		for (size_t i = 0; i < outputs_.size (); i++)
			attach (context->tensors[output_index_[i]], outputs_[i]);
		Qnn_ErrorHandle_t status =
			runtime.qnn->graphExecute (graph_, inputs_.data (), (uint32_t) inputs_.size (),
						   outputs_.data (), (uint32_t) outputs_.size (), nullptr,
						   nullptr);
		if (status != QNN_SUCCESS) {
			TF_LITE_KERNEL_LOG (context, "QNN graph execution failed: %llu",
					    (unsigned long long) status);
			return kTfLiteError;
		}
		return kTfLiteOk;
	}

private:
	// Points the QNN tensor at the TFLite tensor's data
	static void attach (const TfLiteTensor &t, Qnn_Tensor_t &qnn)
	{
		qnn.v1.clientBuf.data = t.data.raw;
		qnn.v1.clientBuf.dataSize = (uint32_t) t.bytes;
	}

	// A QNN tensor and what its pointers point to; kept for the life of the graph
	struct Tensor {
		Qnn_Tensor_t qnn = QNN_TENSOR_INIT;
		std::string name;
		std::vector<uint32_t> dims;
		std::vector<Qnn_ScaleOffset_t> scale_offsets;
		std::vector<uint8_t> data;
	};


	Tensor &new_tensor ()
	{
		tensors_.emplace_back ();
		Tensor &t = tensors_.back ();
		// "t<index>" are TFLite's tensors (tensor()), "x<n>" our own: weights, parameters
		t.name = "x" + std::to_string (tensors_.size ());
		return t;
	}

	bool create (Tensor &t)
	{
		Qnn_TensorV1_t &v = t.qnn.v1;
		v.name = t.name.c_str ();
		v.rank = (uint32_t) t.dims.size ();
		v.dimensions = t.dims.data ();
		v.memType = QNN_TENSORMEMTYPE_RAW;
		if (!t.scale_offsets.empty () &&
		    v.quantizeParams.quantizationEncoding == QNN_QUANTIZATION_ENCODING_AXIS_SCALE_OFFSET) {
			v.quantizeParams.axisScaleOffsetEncoding.numScaleOffsets =
				(uint32_t) t.scale_offsets.size ();
			v.quantizeParams.axisScaleOffsetEncoding.scaleOffset = t.scale_offsets.data ();
		}
		if (v.type == QNN_TENSOR_TYPE_STATIC) {
			v.clientBuf.data = t.data.data ();
			v.clientBuf.dataSize = (uint32_t) t.data.size ();
		}
		if (runtime.qnn->tensorCreateGraphTensor (graph_, &t.qnn) != QNN_SUCCESS) {
			fprintf (stderr, "plinius-tflite: QNN refuses tensor %s\n", t.name.c_str ());
			return false;
		}
		return true;
	}

	// Type and quantization of a TFLite tensor; axis: the quantized axis in QNN's layout
	void describe (Tensor &t, const TfLiteTensor &tensor, int axis = -1)
	{
		Qnn_TensorV1_t &v = t.qnn.v1;
		const TfLiteAffineQuantization *q = affine (tensor);

		for (int i = 0; i < tensor.dims->size; i++)
			t.dims.push_back ((uint32_t) tensor.dims->data[i]);
		switch (tensor.type) {
		case kTfLiteFloat32:
			v.dataType = QNN_DATATYPE_FLOAT_32;
			break;
		case kTfLiteInt8:
			v.dataType = QNN_DATATYPE_SFIXED_POINT_8;
			break;
		case kTfLiteUInt8:
			v.dataType = QNN_DATATYPE_UFIXED_POINT_8;
			break;
		case kTfLiteInt32:
			v.dataType = q ? QNN_DATATYPE_SFIXED_POINT_32 : QNN_DATATYPE_INT_32;
			break;
		default:
			v.dataType = QNN_DATATYPE_UNDEFINED;
		}
		if (!q || tensor.type == kTfLiteFloat32)
			return;
		v.quantizeParams.encodingDefinition = QNN_DEFINITION_DEFINED;
		if (q->scale->size == 1) {
			v.quantizeParams.quantizationEncoding = QNN_QUANTIZATION_ENCODING_SCALE_OFFSET;
			v.quantizeParams.scaleOffsetEncoding.scale = q->scale->data[0];
			v.quantizeParams.scaleOffsetEncoding.offset =
				q->zero_point && q->zero_point->size > 0 ? -q->zero_point->data[0] : 0;
			return;
		}
		v.quantizeParams.quantizationEncoding = QNN_QUANTIZATION_ENCODING_AXIS_SCALE_OFFSET;
		v.quantizeParams.axisScaleOffsetEncoding.axis = axis >= 0 ? axis : q->quantized_dimension;
		for (int i = 0; i < q->scale->size; i++)
			t.scale_offsets.push_back (
				{ q->scale->data[i],
				  q->zero_point && i < q->zero_point->size ? -q->zero_point->data[i] : 0 });
	}

	// The QNN tensor of a TFLite tensor; constants become static with their data as is
	Tensor *tensor (TfLiteContext *context, int index)
	{
		auto found = by_index_.find (index);
		if (found != by_index_.end ())
			return found->second;
		const TfLiteTensor &tflite = context->tensors[index];
		Tensor &t = new_tensor ();
		t.name = "t" + std::to_string (index);
		describe (t, tflite);
		if (is_constant (tflite)) {
			t.qnn.v1.type = QNN_TENSOR_TYPE_STATIC;
			t.data.assign (tflite.data.raw, tflite.data.raw + tflite.bytes);
		} else if (outputs_set_.count (index))
			t.qnn.v1.type = QNN_TENSOR_TYPE_APP_READ;
		else if (inputs_set_.count (index))
			t.qnn.v1.type = QNN_TENSOR_TYPE_APP_WRITE;
		else
			t.qnn.v1.type = QNN_TENSOR_TYPE_NATIVE;
		if (!create (t))
			return nullptr;
		by_index_[index] = &t;
		if (t.qnn.v1.type == QNN_TENSOR_TYPE_APP_WRITE) {
			inputs_.push_back (t.qnn);
			input_index_.push_back (index);
		} else if (t.qnn.v1.type == QNN_TENSOR_TYPE_APP_READ) {
			outputs_.push_back (t.qnn);
			output_index_.push_back (index);
		}
		return &t;
	}

	// A static uint32 tensor as parameter of an operation
	Tensor *u32 (std::vector<uint32_t> dims, std::vector<uint32_t> values)
	{
		Tensor &t = new_tensor ();
		t.qnn.v1.type = QNN_TENSOR_TYPE_STATIC;
		t.qnn.v1.dataType = QNN_DATATYPE_UINT_32;
		t.dims = std::move (dims);
		t.data.resize (values.size () * 4);
		memcpy (t.data.data (), values.data (), t.data.size ());
		return create (t) ? &t : nullptr;
	}

	static Qnn_Param_t tensor_param (const char *name, Tensor *t)
	{
		Qnn_Param_t p = QNN_PARAM_INIT;
		p.paramType = QNN_PARAMTYPE_TENSOR;
		p.name = name;
		p.tensorParam = t->qnn;
		return p;
	}

	static Qnn_Param_t scalar (const char *name, Qnn_DataType_t type, double value)
	{
		Qnn_Param_t p = QNN_PARAM_INIT;
		p.paramType = QNN_PARAMTYPE_SCALAR;
		p.name = name;
		p.scalarParam.dataType = type;
		if (type == QNN_DATATYPE_FLOAT_32)
			p.scalarParam.floatValue = (float) value;
		else if (type == QNN_DATATYPE_BOOL_8)
			p.scalarParam.bool8Value = value != 0;
		else
			p.scalarParam.uint32Value = (uint32_t) value;
		return p;
	}

	bool add_node (const char *type, std::vector<Tensor *> in, Tensor *out,
		       std::vector<Qnn_Param_t> params = {})
	{
		std::vector<Qnn_Tensor_t> inputs;
		Qnn_Tensor_t output = out->qnn;
		std::string name = "n" + std::to_string (++nodes_);
		Qnn_OpConfig_t op = QNN_OPCONFIG_INIT;

		for (Tensor *t : in)
			inputs.push_back (t->qnn);
		op.v1.name = name.c_str ();
		op.v1.packageName = kPackage;
		op.v1.typeName = type;
		op.v1.numOfParams = (uint32_t) params.size ();
		op.v1.params = params.data ();
		op.v1.numOfInputs = (uint32_t) inputs.size ();
		op.v1.inputTensors = inputs.data ();
		op.v1.numOfOutputs = 1;
		op.v1.outputTensors = &output;
		if (runtime.qnn->graphAddNode (graph_, op) != QNN_SUCCESS) {
			fprintf (stderr, "plinius-tflite: QNN refuses %s\n", type);
			return false;
		}
		return true;
	}

	// The output of an operation with a fused activation: a tensor in between, then the activation
	Tensor *before_activation (TfLiteContext *context, int output, TfLiteFusedActivation activation)
	{
		if (activation == kTfLiteActNone)
			return tensor (context, output);
		Tensor &t = new_tensor ();
		describe (t, context->tensors[output]);
		t.qnn.v1.type = QNN_TENSOR_TYPE_NATIVE;
		if (!create (t))
			return nullptr;
		pending_activation_ = activation;
		pending_output_ = output;
		return &t;
	}

	bool finish_activation (TfLiteContext *context, Tensor *between)
	{
		if (pending_activation_ == kTfLiteActNone)
			return true;
		TfLiteFusedActivation activation = pending_activation_;
		pending_activation_ = kTfLiteActNone;
		Tensor *out = tensor (context, pending_output_);
		if (!out)
			return false;
		switch (activation) {
		case kTfLiteActRelu:
			return add_node ("Relu", { between }, out);
		case kTfLiteActRelu6:
			return relu_min_max (between, out, 0, 6);
		case kTfLiteActReluN1To1:
			return relu_min_max (between, out, -1, 1);
		case kTfLiteActTanh:
			return add_node ("Tanh", { between }, out);
		case kTfLiteActSigmoid:
			return add_node ("Sigmoid", { between }, out);
		default:
			return false;
		}
	}

	bool relu_min_max (Tensor *in, Tensor *out, float low, float high)
	{
		return add_node ("ReluMinMax", { in }, out,
				 { scalar ("min_value", QNN_DATATYPE_FLOAT_32, low),
				   scalar ("max_value", QNN_DATATYPE_FLOAT_32, high) });
	}

	// Explicit padding as TFLite computes it for SAME (and none for VALID)
	static void padding (int in, int out, int stride, int filter, int dilation, uint32_t *before,
			     uint32_t *after)
	{
		int total = (out - 1) * stride + (filter - 1) * dilation + 1 - in;
		if (total < 0)
			total = 0;
		*before = (uint32_t) (total / 2);
		*after = (uint32_t) (total - total / 2);
	}

	bool conv (TfLiteContext *context, const TfLiteNode *node, bool depthwise);
	bool pool (TfLiteContext *context, const TfLiteNode *node, bool average);
	bool build (TfLiteContext *context, const TfLiteNode *node, int code);

	bool voted_ = false;
	Qnn_ContextHandle_t context_ = nullptr;
	Qnn_GraphHandle_t graph_ = nullptr;
	std::deque<Tensor> tensors_;
	std::map<int, Tensor *> by_index_;
	std::set<int> inputs_set_, outputs_set_;
	std::vector<Qnn_Tensor_t> inputs_, outputs_;
	std::vector<int> input_index_, output_index_;
	bool has_float_ = false;
	int nodes_ = 0;
	TfLiteFusedActivation pending_activation_ = kTfLiteActNone;
	int pending_output_ = -1;
};

bool
Kernel::conv (TfLiteContext *context, const TfLiteNode *node, bool depthwise)
{
	const TfLiteTensor &in = context->tensors[node->inputs->data[0]];
	const TfLiteTensor &w = context->tensors[node->inputs->data[1]];
	const TfLiteTensor &out = context->tensors[node->outputs->data[0]];
	int stride_h, stride_w, dil_h, dil_w;
	TfLitePadding pad;
	TfLiteFusedActivation activation;

	if (depthwise) {
		const auto *p = static_cast<const TfLiteDepthwiseConvParams *> (node->builtin_data);
		stride_h = p->stride_height, stride_w = p->stride_width;
		dil_h = p->dilation_height_factor, dil_w = p->dilation_width_factor;
		pad = p->padding, activation = p->activation;
	} else {
		const auto *p = static_cast<const TfLiteConvParams *> (node->builtin_data);
		stride_h = p->stride_height, stride_w = p->stride_width;
		dil_h = p->dilation_height_factor, dil_w = p->dilation_width_factor;
		pad = p->padding, activation = p->activation;
	}
	(void) pad;
	int kh = w.dims->data[1], kw = w.dims->data[2];

	// Weights: TFLite has [O, H, W, I] (depthwise [1, H, W, C*M]); QNN wants [H, W, I, O]
	// (depthwise [H, W, 1, C*M], the same bytes)
	Tensor &weights = new_tensor ();
	weights.qnn.v1.type = QNN_TENSOR_TYPE_STATIC;
	describe (weights, w, 3);
	if (depthwise) {
		weights.dims = { (uint32_t) kh, (uint32_t) kw, 1, (uint32_t) w.dims->data[3] };
		weights.data.assign (w.data.raw, w.data.raw + w.bytes);
	} else {
		int o = w.dims->data[0], i = w.dims->data[3];
		size_t element = w.bytes / ((size_t) o * kh * kw * i);
		weights.dims = { (uint32_t) kh, (uint32_t) kw, (uint32_t) i, (uint32_t) o };
		weights.data.resize (w.bytes);
		for (int a = 0; a < o; a++)
			for (int y = 0; y < kh; y++)
				for (int x = 0; x < kw; x++)
					for (int b = 0; b < i; b++)
						memcpy (&weights.data[(((size_t) y * kw + x) * i + b) * o * element +
								      a * element],
							&w.data.raw[(((size_t) a * kh + y) * kw + x) * i * element +
								    b * element],
							element);
	}
	if (!create (weights))
		return false;

	std::vector<Tensor *> inputs = { tensor (context, node->inputs->data[0]), &weights };
	if (node->inputs->size > 2 && node->inputs->data[2] >= 0)
		inputs.push_back (tensor (context, node->inputs->data[2]));
	for (Tensor *t : inputs)
		if (!t)
			return false;

	uint32_t pads[4];
	padding (in.dims->data[1], out.dims->data[1], stride_h, kh, dil_h, &pads[0], &pads[1]);
	padding (in.dims->data[2], out.dims->data[2], stride_w, kw, dil_w, &pads[2], &pads[3]);
	Tensor *stride = u32 ({ 2 }, { (uint32_t) stride_h, (uint32_t) stride_w });
	Tensor *pad_amount = u32 ({ 2, 2 }, { pads[0], pads[1], pads[2], pads[3] });
	Tensor *dilation = u32 ({ 2 }, { (uint32_t) dil_h, (uint32_t) dil_w });
	if (!stride || !pad_amount || !dilation)
		return false;
	std::vector<Qnn_Param_t> params = { tensor_param ("stride", stride),
					    tensor_param ("pad_amount", pad_amount),
					    tensor_param ("dilation", dilation) };
	if (!depthwise && in.dims->data[3] != w.dims->data[3])
		params.push_back (scalar ("group", QNN_DATATYPE_UINT_32,
					  in.dims->data[3] / w.dims->data[3]));
	Tensor *between = before_activation (context, node->outputs->data[0], activation);
	return between && add_node (depthwise ? "DepthWiseConv2d" : "Conv2d", inputs, between, params) &&
	       finish_activation (context, between);
}

bool
Kernel::pool (TfLiteContext *context, const TfLiteNode *node, bool average)
{
	const auto *p = static_cast<const TfLitePoolParams *> (node->builtin_data);
	const TfLiteTensor &in = context->tensors[node->inputs->data[0]];
	const TfLiteTensor &out = context->tensors[node->outputs->data[0]];
	uint32_t pads[4];

	padding (in.dims->data[1], out.dims->data[1], p->stride_height, p->filter_height, 1, &pads[0],
		 &pads[1]);
	padding (in.dims->data[2], out.dims->data[2], p->stride_width, p->filter_width, 1, &pads[2],
		 &pads[3]);
	Tensor *filter = u32 ({ 2 }, { (uint32_t) p->filter_height, (uint32_t) p->filter_width });
	Tensor *stride = u32 ({ 2 }, { (uint32_t) p->stride_height, (uint32_t) p->stride_width });
	Tensor *pad_amount = u32 ({ 2, 2 }, { pads[0], pads[1], pads[2], pads[3] });
	Tensor *x = tensor (context, node->inputs->data[0]);
	if (!filter || !stride || !pad_amount || !x)
		return false;
	std::vector<Qnn_Param_t> params = { tensor_param ("filter_size", filter),
					    tensor_param ("stride", stride),
					    tensor_param ("pad_amount", pad_amount) };
	// TFLite averages over the input only, not over the padding
	if (average)
		params.push_back (scalar ("count_pad_for_edges", QNN_DATATYPE_BOOL_8, 0));
	Tensor *between = before_activation (context, node->outputs->data[0], p->activation);
	return between && add_node (average ? "PoolAvg2d" : "PoolMax2d", { x }, between, params) &&
	       finish_activation (context, between);
}

// Values of a constant int32 tensor, negative axes turned into positive ones for rank
std::vector<uint32_t>
constant_values (const TfLiteTensor &tensor, int rank = 0)
{
	std::vector<uint32_t> values;
	for (size_t i = 0; i < tensor.bytes / 4; i++) {
		int32_t v = tensor.data.i32[i];
		values.push_back ((uint32_t) (v < 0 && rank ? v + rank : v));
	}
	return values;
}

bool
Kernel::build (TfLiteContext *context, const TfLiteNode *node, int code)
{
	const int out_index = node->outputs->data[0];
	const TfLiteTensor &in = context->tensors[node->inputs->data[0]];
	const int rank = in.dims->size;
	auto one = [&] (const char *type, std::vector<Qnn_Param_t> params = {}) {
		Tensor *x = tensor (context, node->inputs->data[0]);
		Tensor *out = tensor (context, out_index);
		return x && out && add_node (type, { x }, out, params);
	};
	auto two = [&] (const char *type, TfLiteFusedActivation activation) {
		Tensor *a = tensor (context, node->inputs->data[0]);
		Tensor *b = tensor (context, node->inputs->data[1]);
		Tensor *between = before_activation (context, out_index, activation);
		return a && b && between && add_node (type, { a, b }, between) &&
		       finish_activation (context, between);
	};

	switch (code) {
	case kTfLiteBuiltinConv2d:
		return conv (context, node, false);
	case kTfLiteBuiltinDepthwiseConv2d:
		return conv (context, node, true);
	case kTfLiteBuiltinAveragePool2d:
		return pool (context, node, true);
	case kTfLiteBuiltinMaxPool2d:
		return pool (context, node, false);
	case kTfLiteBuiltinFullyConnected: {
		const auto *p = static_cast<const TfLiteFullyConnectedParams *> (node->builtin_data);
		std::vector<Tensor *> inputs;
		for (int i = 0; i < node->inputs->size && i < 3; i++)
			if (node->inputs->data[i] >= 0) {
				Tensor *t = tensor (context, node->inputs->data[i]);
				if (!t)
					return false;
				inputs.push_back (t);
			}
		Tensor *between = before_activation (context, out_index, p->activation);
		return between && add_node ("FullyConnected", inputs, between) &&
		       finish_activation (context, between);
	}
	case kTfLiteBuiltinAdd:
		return two ("ElementWiseAdd",
			    static_cast<const TfLiteAddParams *> (node->builtin_data)->activation);
	case kTfLiteBuiltinMul:
		return two ("ElementWiseMultiply",
			    static_cast<const TfLiteMulParams *> (node->builtin_data)->activation);
	case kTfLiteBuiltinSub:
		return two ("ElementWiseSubtract",
			    static_cast<const TfLiteSubParams *> (node->builtin_data)->activation);
	case kTfLiteBuiltinConcatenation: {
		const auto *p = static_cast<const TfLiteConcatenationParams *> (node->builtin_data);
		std::vector<Tensor *> inputs;
		for (int i = 0; i < node->inputs->size; i++) {
			Tensor *t = tensor (context, node->inputs->data[i]);
			if (!t)
				return false;
			inputs.push_back (t);
		}
		Tensor *between = before_activation (context, out_index, p->activation);
		return between &&
		       add_node ("Concat", inputs, between,
				 { scalar ("axis", QNN_DATATYPE_UINT_32,
					   p->axis < 0 ? p->axis + rank : p->axis) }) &&
		       finish_activation (context, between);
	}
	case kTfLiteBuiltinSoftmax:
		return one ("Softmax",
			    { scalar ("beta", QNN_DATATYPE_FLOAT_32,
				      static_cast<const TfLiteSoftmaxParams *> (node->builtin_data)->beta) });
	case kTfLiteBuiltinReshape:
		return one ("Reshape");
	case kTfLiteBuiltinLogistic:
		return one ("Sigmoid");
	case kTfLiteBuiltinTanh:
		return one ("Tanh");
	case kTfLiteBuiltinRelu:
		return one ("Relu");
	case kTfLiteBuiltinHardSwish:
		return one ("HardSwish");
	case kTfLiteBuiltinRelu6: {
		Tensor *x = tensor (context, node->inputs->data[0]);
		Tensor *out = tensor (context, out_index);
		return x && out && relu_min_max (x, out, 0, 6);
	}
	case kTfLiteBuiltinQuantize:
		return one (in.type == kTfLiteFloat32 ? "Quantize" : "Convert");
	case kTfLiteBuiltinDequantize:
		return one ("Dequantize");
	case kTfLiteBuiltinPrelu: {
		Tensor *x = tensor (context, node->inputs->data[0]);
		Tensor *alpha = tensor (context, node->inputs->data[1]);
		Tensor *out = tensor (context, out_index);
		return x && alpha && out && add_node ("Prelu", { x, alpha }, out);
	}
	case kTfLiteBuiltinResizeNearestNeighbor: {
		const auto *p =
			static_cast<const TfLiteResizeNearestNeighborParams *> (node->builtin_data);
		return one ("ResizeNearestNeighbor",
			    { scalar ("align_corners", QNN_DATATYPE_BOOL_8, p->align_corners),
			      scalar ("half_pixel_centers", QNN_DATATYPE_BOOL_8,
				      p->half_pixel_centers) });
	}
	case kTfLiteBuiltinPad: {
		const TfLiteTensor &amounts = context->tensors[node->inputs->data[1]];
		Tensor *pad_amount = u32 ({ (uint32_t) rank, 2 }, constant_values (amounts));
		return pad_amount && one ("Pad", { tensor_param ("pad_amount", pad_amount),
						    scalar ("scheme", QNN_DATATYPE_UINT_32, 0),
						    scalar ("pad_constant_value",
							    QNN_DATATYPE_FLOAT_32, 0) });
	}
	case kTfLiteBuiltinTranspose: {
		std::vector<uint32_t> perm = constant_values (context->tensors[node->inputs->data[1]]);
		Tensor *t = u32 ({ (uint32_t) perm.size () }, perm);
		return t && one ("Transpose", { tensor_param ("perm", t) });
	}
	case kTfLiteBuiltinMean: {
		std::vector<uint32_t> axes =
			constant_values (context->tensors[node->inputs->data[1]], rank);
		Tensor *t = u32 ({ (uint32_t) axes.size () }, axes);
		const auto *p = static_cast<const TfLiteReducerParams *> (node->builtin_data);
		return t && one ("ReduceMean", { tensor_param ("axes", t),
						 scalar ("keep_dims", QNN_DATATYPE_BOOL_8, p->keep_dims) });
	}
	default:
		return false;
	}
}

TfLiteStatus
Kernel::Init (TfLiteContext *context, const TfLiteDelegateParams *params)
{
	static int graphs = 0;
	std::string name = "plinius" + std::to_string (++graphs);
	const QNN_INTERFACE_VER_TYPE *qnn = runtime.qnn;

	for (int i = 0; i < params->input_tensors->size; i++)
		inputs_set_.insert (params->input_tensors->data[i]);
	for (int i = 0; i < params->output_tensors->size; i++)
		outputs_set_.insert (params->output_tensors->data[i]);

	if (qnn->contextCreate (runtime.backend, runtime.device, nullptr, &context_) != QNN_SUCCESS) {
		TF_LITE_KERNEL_LOG (context, "cannot create a QNN context");
		context_ = nullptr;
		return kTfLiteError;
	}
	// Float partitions exist only where the HTP has float16 (node_supported()); they run in it
	for (int i = 0; i < params->input_tensors->size && !has_float_; i++)
		has_float_ = context->tensors[params->input_tensors->data[i]].type == kTfLiteFloat32;
	for (int i = 0; i < params->output_tensors->size && !has_float_; i++)
		has_float_ = context->tensors[params->output_tensors->data[i]].type == kTfLiteFloat32;
	if (qnn->graphCreate (context_, name.c_str (), has_float_ ? fp16_config () : nullptr,
			      &graph_) != QNN_SUCCESS) {
		TF_LITE_KERNEL_LOG (context, "cannot create a QNN graph");
		return kTfLiteError;
	}
	for (int i = 0; i < params->nodes_to_replace->size; i++) {
		TfLiteNode *node;
		TfLiteRegistration *registration;
		int index = params->nodes_to_replace->data[i];

		if (context->GetNodeAndRegistration (context, index, &node, &registration) != kTfLiteOk ||
		    !build (context, node, registration->builtin_code)) {
			TF_LITE_KERNEL_LOG (context, "QNN cannot take node %d (operation %d)", index,
					    registration ? registration->builtin_code : -1);
			return kTfLiteError;
		}
	}
	// The partition's outputs that no node of ours writes cannot be (TFLite would not ask)
	if (qnn->graphFinalize (graph_, nullptr, nullptr) != QNN_SUCCESS) {
		TF_LITE_KERNEL_LOG (context, "QNN cannot compile the graph");
		return kTfLiteError;
	}
	// The tensors for execution carry the ids QNN gave; their data pointers come in Eval()
	for (size_t i = 0; i < inputs_.size (); i++)
		inputs_[i] = by_index_[input_index_[i]]->qnn;
	for (size_t i = 0; i < outputs_.size (); i++)
		outputs_[i] = by_index_[output_index_[i]]->qnn;
	vote (true);
	voted_ = true;
	return kTfLiteOk;
}

class Delegate : public tflite::SimpleDelegateInterface {
public:
	explicit Delegate (bool allow_fp16) : allow_fp16_ (allow_fp16) {}

	bool IsNodeSupportedByDelegate (const TfLiteRegistration *registration, const TfLiteNode *node,
					TfLiteContext *context) const override
	{
		return node_supported (context, node, registration->builtin_code, allow_fp16_);
	}

	TfLiteStatus Initialize (TfLiteContext *) override
	{
		return get_runtime (nullptr) ? kTfLiteOk : kTfLiteError;
	}

	const char *Name () const override
	{
		return "plinius-qnn-htp";
	}

	std::unique_ptr<tflite::SimpleDelegateKernelInterface> CreateDelegateKernelInterface () override
	{
		return std::make_unique<Kernel> ();
	}

	tflite::SimpleDelegateInterface::Options DelegateOptions () const override
	{
		tflite::SimpleDelegateInterface::Options options;
		// Every partition costs a round trip to the DSP; single operations are not worth it
		options.min_nodes_per_partition = 2;
		return options;
	}

private:
	bool allow_fp16_;
};

} // namespace

bool
available (std::string *error)
{
	return get_runtime (error) != nullptr;
}

TfLiteDelegate *
create (bool allow_fp16, std::string *error)
{
	if (!get_runtime (error))
		return nullptr;
	return tflite::TfLiteDelegateFactory::CreateSimpleDelegate (
		std::make_unique<Delegate> (allow_fp16));
}

void
destroy (TfLiteDelegate *delegate)
{
	tflite::TfLiteDelegateFactory::DeleteSimpleDelegate (delegate);
}

} // namespace pltfl_qnn
