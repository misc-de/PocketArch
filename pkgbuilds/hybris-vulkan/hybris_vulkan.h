/*
 * hybris-vulkan: what the ICD core (hybris_vulkan.c) and the Wayland WSI (wsi_wayland.c) share.
 */
#ifndef HYBRIS_VULKAN_H
#define HYBRIS_VULKAN_H

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>

#define VK_USE_PLATFORM_WAYLAND_KHR
#include <vulkan/vk_icd.h>
#include <vulkan/vulkan.h>

#define HV_EXPORT __attribute__((visibility("default")))

/* How a swapchain gets its images to the compositor, by what the driver can do:
 *  - DMABUF: dma-bufs imported with an explicit LINEAR layout, wl_buffers through
 *    linux-dmabuf (Mali on the Plinius);
 *  - GRALLOC: gralloc buffers that the driver binds through VK_ANDROID_native_buffer, as on
 *    Android, wl_buffers through libhybris' android_wlegl (Adreno on the Edge 50 Ultra, which
 *    imports dma-bufs in YUV formats only and has neither the dma-buf nor the modifier
 *    extension). */
enum hv_wsi {
	HV_WSI_NONE,
	HV_WSI_DMABUF,
	HV_WSI_GRALLOC,
};

#define HV_ANDROID_NATIVE_BUFFER_EXTENSION_NAME "VK_ANDROID_native_buffer"

/* VK_ANDROID_native_buffer: the private interface between Android's loader and its Vulkan
 * driver (frameworks/native/vulkan/include/vulkan/vk_android_native_buffer.h). Neither
 * vulkan-headers nor android-headers ship it; the ABI is fixed by the extension's number 11. */
#define HV_STRUCTURE_TYPE_NATIVE_BUFFER_ANDROID ((VkStructureType)1000010000)

/* Android's native_handle_t (cutils/native_handle.h): fds first, then ints */
struct hv_native_handle {
	int version;
	int numFds;
	int numInts;
	int data[];
};

struct hv_native_buffer_usage2 {
	uint64_t consumer;
	uint64_t producer;
};

struct hv_native_buffer {
	VkStructureType sType;
	const void *pNext;
	const struct hv_native_handle *handle;
	int stride;
	int format;
	int usage;				/* up to spec version 5 */
	struct hv_native_buffer_usage2 usage2;	/* spec version 6 */
	uint64_t usage3;			/* spec version 9 */
};

typedef VkResult(VKAPI_PTR *PFN_vkGetSwapchainGrallocUsageANDROID)(VkDevice device, VkFormat format,
								   VkImageUsageFlags imageUsage, int *grallocUsage);
typedef VkResult(VKAPI_PTR *PFN_vkGetSwapchainGrallocUsage2ANDROID)(VkDevice device, VkFormat format,
								    VkImageUsageFlags imageUsage,
								    VkFlags swapchainImageUsage,
								    uint64_t *grallocConsumerUsage,
								    uint64_t *grallocProducerUsage);
typedef VkResult(VKAPI_PTR *PFN_vkAcquireImageANDROID)(VkDevice device, VkImage image, int nativeFenceFd,
						       VkSemaphore semaphore, VkFence fence);
typedef VkResult(VKAPI_PTR *PFN_vkQueueSignalReleaseImageANDROID)(VkQueue queue, uint32_t waitSemaphoreCount,
								  const VkSemaphore *pWaitSemaphores, VkImage image,
								  int *pNativeFenceFd);

/* libhybris' gralloc (libgralloc.so); its header is not installed. buffer_handle_t is a pointer
 * to a native handle that gralloc keeps registered in this process. */
void hybris_gralloc_initialize(int framebuffer);
int hybris_gralloc_allocate(int width, int height, int format, int usage, const struct hv_native_handle **handle,
			    uint32_t *stride);
int hybris_gralloc_release(const struct hv_native_handle *handle, int was_allocated);

/* The driver's instance-level functions, taken from the first instance this ICD creates. The
 * driver hands out the same pointers for every instance. */
struct hv_driver {
	PFN_vkGetInstanceProcAddr GetInstanceProcAddr;
	PFN_vkCreateDevice CreateDevice;
	PFN_vkEnumerateDeviceExtensionProperties EnumerateDeviceExtensionProperties;
	PFN_vkGetDeviceProcAddr GetDeviceProcAddr;
};
extern struct hv_driver hv_drv;

/* One VkDevice of the driver, with the driver functions the WSI calls */
struct hv_device {
	struct hv_device *next;
	VkDevice handle;
	VkPhysicalDevice physical_device;
	/* The application enabled VK_KHR_swapchain */
	bool swapchain;
	/* How its swapchains reach the compositor */
	enum hv_wsi wsi;
	/* VK_KHR_external_semaphore_fd and VK_KHR_external_fence_fd are on: an acquired image's
	 * semaphore and fence are signalled by importing an already signalled sync file */
	bool sync_fd_import;
	/* The first queue the application asked for: the fallback to signal an acquire with an
	 * empty submission, under queue_lock */
	VkQueue queue;
	pthread_mutex_t queue_lock;

	PFN_vkDestroyDevice DestroyDevice;
	PFN_vkGetDeviceQueue GetDeviceQueue;
	PFN_vkQueueSubmit QueueSubmit;
	PFN_vkCreateImage CreateImage;
	PFN_vkDestroyImage DestroyImage;
	PFN_vkGetImageSubresourceLayout GetImageSubresourceLayout;
	PFN_vkGetImageMemoryRequirements GetImageMemoryRequirements;
	PFN_vkAllocateMemory AllocateMemory;
	PFN_vkFreeMemory FreeMemory;
	PFN_vkBindImageMemory BindImageMemory;
	PFN_vkGetMemoryFdPropertiesKHR GetMemoryFdPropertiesKHR;
	PFN_vkCreateFence CreateFence;
	PFN_vkDestroyFence DestroyFence;
	PFN_vkWaitForFences WaitForFences;
	PFN_vkResetFences ResetFences;
	PFN_vkImportSemaphoreFdKHR ImportSemaphoreFdKHR;
	PFN_vkImportFenceFdKHR ImportFenceFdKHR;
	/* VK_ANDROID_native_buffer, for HV_WSI_GRALLOC */
	PFN_vkGetSwapchainGrallocUsageANDROID GetSwapchainGrallocUsageANDROID;
	PFN_vkGetSwapchainGrallocUsage2ANDROID GetSwapchainGrallocUsage2ANDROID;
	PFN_vkAcquireImageANDROID AcquireImageANDROID;
	PFN_vkQueueSignalReleaseImageANDROID QueueSignalReleaseImageANDROID;
};

struct hv_device *hv_device_find(VkDevice device);

/* The swapchain path the driver behind a physical device allows */
enum hv_wsi hv_physical_device_wsi(VkPhysicalDevice physical_device);

/* Wayland WSI (wsi_wayland.c): the functions it implements, by name; NULL for any other name */
PFN_vkVoidFunction hv_wsi_instance_function(const char *name);
PFN_vkVoidFunction hv_wsi_device_function(const char *name);

/* The extensions the WSI adds to the driver's lists */
extern const VkExtensionProperties hv_wsi_instance_extensions[];
extern const uint32_t hv_wsi_instance_extension_count;
extern const VkExtensionProperties hv_wsi_device_extensions[];
extern const uint32_t hv_wsi_device_extension_count;

#endif
