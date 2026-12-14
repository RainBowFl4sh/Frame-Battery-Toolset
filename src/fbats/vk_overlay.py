"""Pure-Python Vulkan 1.1 double-buffered texture uploader for OpenVR dashboard overlays.

Mirrors the exact zero-flicker Vulkan GPU upload pipeline proven on Steam Frame
(``VkImage`` double-buffering + host-visible staging buffer + ``vkCmdCopyBufferToImage``
-> ``IVROverlay::SetOverlayTexture``), without requiring a C++ compiler on the headset.

Every struct size and constant is verified against Linux LP64 ``<vulkan/vulkan.h>``
and Valve OpenVR 2.15.6 ``openvr.h``.
"""

from __future__ import annotations

import ctypes
import logging

log = logging.getLogger(__name__)

# Vulkan constants (LP64 Linux)
VK_SUCCESS = 0
VK_API_VERSION_1_1 = (1 << 22) | (1 << 12)
VK_STRUCTURE_TYPE_APPLICATION_INFO = 0
VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO = 1
VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO = 2
VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO = 3
VK_STRUCTURE_TYPE_SUBMIT_INFO = 4
VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO = 5
VK_STRUCTURE_TYPE_FENCE_CREATE_INFO = 8
VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO = 12
VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO = 14
VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO = 39
VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO = 40
VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO = 42
VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER = 45

VK_FORMAT_R8G8B8A8_UNORM = 37
VK_IMAGE_TYPE_2D = 1
VK_SAMPLE_COUNT_1_BIT = 1
VK_IMAGE_TILING_OPTIMAL = 0
VK_IMAGE_USAGE_TRANSFER_SRC_BIT = 1
VK_IMAGE_USAGE_TRANSFER_DST_BIT = 2
VK_IMAGE_USAGE_SAMPLED_BIT = 4
VK_BUFFER_USAGE_TRANSFER_SRC_BIT = 1
VK_SHARING_MODE_EXCLUSIVE = 0
VK_IMAGE_LAYOUT_UNDEFINED = 0
VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL = 6
VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL = 7
VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT = 1
VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT = 2
VK_MEMORY_PROPERTY_HOST_COHERENT_BIT = 4
VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT = 2
VK_COMMAND_BUFFER_LEVEL_PRIMARY = 0
VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT = 1
VK_IMAGE_ASPECT_COLOR_BIT = 1
VK_QUEUE_GRAPHICS_BIT = 1
VK_QUEUE_FAMILY_IGNORED = 0xFFFFFFFF
VK_ACCESS_TRANSFER_READ_BIT = 0x00000800
VK_ACCESS_TRANSFER_WRITE_BIT = 0x00001000
VK_ACCESS_SHADER_READ_BIT = 0x00000020
VK_PIPELINE_STAGE_TRANSFER_BIT = 0x00001000
VK_PIPELINE_STAGE_ALL_COMMANDS_BIT = 0x00010000

VR_TEXTURE_TYPE_VULKAN = 2
VR_COLOR_SPACE_GAMMA = 1


class VkApplicationInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("pApplicationName", ctypes.c_char_p),
        ("applicationVersion", ctypes.c_uint32),
        ("pEngineName", ctypes.c_char_p),
        ("engineVersion", ctypes.c_uint32),
        ("apiVersion", ctypes.c_uint32),
    ]


class VkInstanceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("pApplicationInfo", ctypes.POINTER(VkApplicationInfo)),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.POINTER(ctypes.c_char_p)),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.POINTER(ctypes.c_char_p)),
    ]


class VkExtensionProperties(ctypes.Structure):
    _fields_ = [
        ("extensionName", ctypes.c_char * 256),
        ("specVersion", ctypes.c_uint32),
    ]


class VkExtent3D(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("depth", ctypes.c_uint32),
    ]


class VkOffset3D(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
        ("z", ctypes.c_int32),
    ]


class VkQueueFamilyProperties(ctypes.Structure):
    _fields_ = [
        ("queueFlags", ctypes.c_uint32),
        ("queueCount", ctypes.c_uint32),
        ("timestampValidBits", ctypes.c_uint32),
        ("minImageTransferGranularity", VkExtent3D),
    ]


class VkDeviceQueueCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("queueFamilyIndex", ctypes.c_uint32),
        ("queueCount", ctypes.c_uint32),
        ("pQueuePriorities", ctypes.POINTER(ctypes.c_float)),
    ]


class VkDeviceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("queueCreateInfoCount", ctypes.c_uint32),
        ("pQueueCreateInfos", ctypes.POINTER(VkDeviceQueueCreateInfo)),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.POINTER(ctypes.c_char_p)),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.POINTER(ctypes.c_char_p)),
        ("pEnabledFeatures", ctypes.c_void_p),
    ]


class VkCommandPoolCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("queueFamilyIndex", ctypes.c_uint32),
    ]


class VkMemoryType(ctypes.Structure):
    _fields_ = [
        ("propertyFlags", ctypes.c_uint32),
        ("heapIndex", ctypes.c_uint32),
    ]


class VkMemoryHeap(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint64),
        ("flags", ctypes.c_uint32),
    ]


class VkPhysicalDeviceMemoryProperties(ctypes.Structure):
    _fields_ = [
        ("memoryTypeCount", ctypes.c_uint32),
        ("memoryTypes", VkMemoryType * 32),
        ("memoryHeapCount", ctypes.c_uint32),
        ("memoryHeaps", VkMemoryHeap * 16),
    ]


class VkImageCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("imageType", ctypes.c_uint32),
        ("format", ctypes.c_uint32),
        ("extent", VkExtent3D),
        ("mipLevels", ctypes.c_uint32),
        ("arrayLayers", ctypes.c_uint32),
        ("samples", ctypes.c_uint32),
        ("tiling", ctypes.c_uint32),
        ("usage", ctypes.c_uint32),
        ("sharingMode", ctypes.c_uint32),
        ("queueFamilyIndexCount", ctypes.c_uint32),
        ("pQueueFamilyIndices", ctypes.c_void_p),
        ("initialLayout", ctypes.c_uint32),
    ]


class VkMemoryRequirements(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint64),
        ("alignment", ctypes.c_uint64),
        ("memoryTypeBits", ctypes.c_uint32),
    ]


class VkMemoryAllocateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("allocationSize", ctypes.c_uint64),
        ("memoryTypeIndex", ctypes.c_uint32),
    ]


class VkBufferCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("size", ctypes.c_uint64),
        ("usage", ctypes.c_uint32),
        ("sharingMode", ctypes.c_uint32),
        ("queueFamilyIndexCount", ctypes.c_uint32),
        ("pQueueFamilyIndices", ctypes.c_void_p),
    ]


class VkCommandBufferAllocateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("commandPool", ctypes.c_uint64),
        ("level", ctypes.c_uint32),
        ("commandBufferCount", ctypes.c_uint32),
    ]


class VkFenceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
    ]


class VkCommandBufferBeginInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("pInheritanceInfo", ctypes.c_void_p),
    ]


class VkImageSubresourceRange(ctypes.Structure):
    _fields_ = [
        ("aspectMask", ctypes.c_uint32),
        ("baseMipLevel", ctypes.c_uint32),
        ("levelCount", ctypes.c_uint32),
        ("baseArrayLayer", ctypes.c_uint32),
        ("layerCount", ctypes.c_uint32),
    ]


class VkImageMemoryBarrier(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("srcAccessMask", ctypes.c_uint32),
        ("dstAccessMask", ctypes.c_uint32),
        ("oldLayout", ctypes.c_uint32),
        ("newLayout", ctypes.c_uint32),
        ("srcQueueFamilyIndex", ctypes.c_uint32),
        ("dstQueueFamilyIndex", ctypes.c_uint32),
        ("image", ctypes.c_uint64),
        ("subresourceRange", VkImageSubresourceRange),
    ]


class VkImageSubresourceLayers(ctypes.Structure):
    _fields_ = [
        ("aspectMask", ctypes.c_uint32),
        ("mipLevel", ctypes.c_uint32),
        ("baseArrayLayer", ctypes.c_uint32),
        ("layerCount", ctypes.c_uint32),
    ]


class VkBufferImageCopy(ctypes.Structure):
    _fields_ = [
        ("bufferOffset", ctypes.c_uint64),
        ("bufferRowLength", ctypes.c_uint32),
        ("bufferImageHeight", ctypes.c_uint32),
        ("imageSubresource", VkImageSubresourceLayers),
        ("imageOffset", VkOffset3D),
        ("imageExtent", VkExtent3D),
    ]


class VkSubmitInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_uint32),
        ("pNext", ctypes.c_void_p),
        ("waitSemaphoreCount", ctypes.c_uint32),
        ("pWaitSemaphores", ctypes.c_void_p),
        ("pWaitDstStageMask", ctypes.c_void_p),
        ("commandBufferCount", ctypes.c_uint32),
        ("pCommandBuffers", ctypes.c_void_p),
        ("signalSemaphoreCount", ctypes.c_uint32),
        ("pSignalSemaphores", ctypes.c_void_p),
    ]


class VRVulkanTextureData_t(ctypes.Structure):
    _fields_ = [
        ("m_nImage", ctypes.c_uint64),
        ("m_pDevice", ctypes.c_void_p),
        ("m_pPhysicalDevice", ctypes.c_void_p),
        ("m_pInstance", ctypes.c_void_p),
        ("m_pQueue", ctypes.c_void_p),
        ("m_nQueueFamilyIndex", ctypes.c_uint32),
        ("m_nWidth", ctypes.c_uint32),
        ("m_nHeight", ctypes.c_uint32),
        ("m_nFormat", ctypes.c_uint32),
        ("m_nSampleCount", ctypes.c_uint32),
    ]


class VRTexture_t(ctypes.Structure):
    _fields_ = [
        ("handle", ctypes.c_void_p),
        ("eType", ctypes.c_int32),
        ("eColorSpace", ctypes.c_int32),
    ]


def _load_vulkan() -> ctypes.CDLL | None:
    for name in ("libvulkan.so.1", "libvulkan.so"):
        try:
            vk = ctypes.CDLL(name)
            break
        except OSError:
            continue
    else:
        return None

    u32 = ctypes.c_uint32
    u64 = ctypes.c_uint64
    i32 = ctypes.c_int32
    vp = ctypes.c_void_p
    p_u32 = ctypes.POINTER(u32)
    p_u64 = ctypes.POINTER(u64)
    p_vp = ctypes.POINTER(vp)

    sigs = {
        "vkEnumerateInstanceExtensionProperties": (i32, [ctypes.c_char_p, p_u32, vp]),
        "vkCreateInstance": (i32, [ctypes.POINTER(VkInstanceCreateInfo), vp, p_vp]),
        "vkDestroyInstance": (None, [vp, vp]),
        "vkEnumeratePhysicalDevices": (i32, [vp, p_u32, p_vp]),
        "vkGetPhysicalDeviceQueueFamilyProperties": (None, [vp, p_u32, vp]),
        "vkEnumerateDeviceExtensionProperties": (i32, [vp, ctypes.c_char_p, p_u32, vp]),
        "vkGetPhysicalDeviceMemoryProperties": (None, [vp, ctypes.POINTER(VkPhysicalDeviceMemoryProperties)]),
        "vkCreateDevice": (i32, [vp, ctypes.POINTER(VkDeviceCreateInfo), vp, p_vp]),
        "vkDestroyDevice": (None, [vp, vp]),
        "vkDeviceWaitIdle": (i32, [vp]),
        "vkGetDeviceQueue": (None, [vp, u32, u32, p_vp]),
        "vkCreateCommandPool": (i32, [vp, ctypes.POINTER(VkCommandPoolCreateInfo), vp, p_u64]),
        "vkDestroyCommandPool": (None, [vp, u64, vp]),
        "vkCreateImage": (i32, [vp, ctypes.POINTER(VkImageCreateInfo), vp, p_u64]),
        "vkDestroyImage": (None, [vp, u64, vp]),
        "vkGetImageMemoryRequirements": (None, [vp, u64, ctypes.POINTER(VkMemoryRequirements)]),
        "vkAllocateMemory": (i32, [vp, ctypes.POINTER(VkMemoryAllocateInfo), vp, p_u64]),
        "vkFreeMemory": (None, [vp, u64, vp]),
        "vkBindImageMemory": (i32, [vp, u64, u64, u64]),
        "vkCreateBuffer": (i32, [vp, ctypes.POINTER(VkBufferCreateInfo), vp, p_u64]),
        "vkDestroyBuffer": (None, [vp, u64, vp]),
        "vkGetBufferMemoryRequirements": (None, [vp, u64, ctypes.POINTER(VkMemoryRequirements)]),
        "vkBindBufferMemory": (i32, [vp, u64, u64, u64]),
        "vkMapMemory": (i32, [vp, u64, u64, u64, u32, p_vp]),
        "vkUnmapMemory": (None, [vp, u64]),
        "vkAllocateCommandBuffers": (i32, [vp, ctypes.POINTER(VkCommandBufferAllocateInfo), p_vp]),
        "vkFreeCommandBuffers": (None, [vp, u64, u32, p_vp]),
        "vkCreateFence": (i32, [vp, ctypes.POINTER(VkFenceCreateInfo), vp, p_u64]),
        "vkDestroyFence": (None, [vp, u64, vp]),
        "vkResetFences": (i32, [vp, u32, p_u64]),
        "vkWaitForFences": (i32, [vp, u32, p_u64, u32, u64]),
        "vkResetCommandBuffer": (i32, [vp, u32]),
        "vkBeginCommandBuffer": (i32, [vp, ctypes.POINTER(VkCommandBufferBeginInfo)]),
        "vkEndCommandBuffer": (i32, [vp]),
        "vkCmdPipelineBarrier": (
            None,
            [vp, u32, u32, u32, u32, vp, u32, vp, u32, ctypes.POINTER(VkImageMemoryBarrier)],
        ),
        "vkCmdCopyBufferToImage": (
            None,
            [vp, u64, u64, u32, u32, ctypes.POINTER(VkBufferImageCopy)],
        ),
        "vkQueueSubmit": (i32, [vp, u32, ctypes.POINTER(VkSubmitInfo), u64]),
    }
    for fn_name, (restype, argtypes) in sigs.items():
        fn = getattr(vk, fn_name, None)
        if fn is None:
            log.warning("Vulkan symbol missing: %s", fn_name)
            return None
        fn.restype = restype
        fn.argtypes = argtypes
    return vk


class VulkanOverlayUploader:
    """Manages a minimal Vulkan 1.1 context and double-buffered 2D overlay textures."""

    def __init__(self) -> None:
        self._vk: ctypes.CDLL | None = None
        self.instance = ctypes.c_void_p(0)
        self.phys_dev = ctypes.c_void_p(0)
        self.device = ctypes.c_void_p(0)
        self.queue = ctypes.c_void_p(0)
        self.queue_family = 0
        self.cmd_pool = ctypes.c_uint64(0)

        self.width = 0
        self.height = 0
        self.images = [ctypes.c_uint64(0), ctypes.c_uint64(0)]
        self.image_mem = [ctypes.c_uint64(0), ctypes.c_uint64(0)]
        self.image_used = [False, False]
        self._next = 0

        self.staging_buf = ctypes.c_uint64(0)
        self.staging_mem = ctypes.c_uint64(0)
        self.staging_ptr = ctypes.c_void_p(0)
        self.cmd_buf = ctypes.c_void_p(0)
        self.fence = ctypes.c_uint64(0)

    @property
    def ready(self) -> bool:
        return bool(self.device.value and self.fence.value)

    def _find_mem_type(self, type_bits: int, required_props: int) -> int | None:
        props = VkPhysicalDeviceMemoryProperties()
        self._vk.vkGetPhysicalDeviceMemoryProperties(self.phys_dev, ctypes.byref(props))
        for i in range(props.memoryTypeCount):
            if (type_bits & (1 << i)) and (props.memoryTypes[i].propertyFlags & required_props) == required_props:
                return i
        return None

    def init(
        self,
        width: int,
        height: int,
        instance_ext_str: str,
        get_output_device_fn,
        get_device_exts_fn,
    ) -> bool:
        self.destroy()
        vk = _load_vulkan()
        if vk is None:
            log.warning("libvulkan.so.1 not available")
            return False
        self._vk = vk

        # 1) Filter OpenVR-required instance extensions against available ones
        cnt = ctypes.c_uint32(0)
        vk.vkEnumerateInstanceExtensionProperties(None, ctypes.byref(cnt), None)
        avail_inst = (VkExtensionProperties * cnt.value)()
        if cnt.value:
            vk.vkEnumerateInstanceExtensionProperties(None, ctypes.byref(cnt), avail_inst)
        avail_inst_set = {e.extensionName.decode("utf-8", errors="ignore") for e in avail_inst}
        inst_exts = [n.encode("utf-8") for n in instance_ext_str.split() if n in avail_inst_set]
        inst_ext_arr = (ctypes.c_char_p * len(inst_exts))(*inst_exts) if inst_exts else None

        app_info = VkApplicationInfo(
            sType=VK_STRUCTURE_TYPE_APPLICATION_INFO,
            pApplicationName=b"FBaTs",
            apiVersion=VK_API_VERSION_1_1,
        )
        inst_info = VkInstanceCreateInfo(
            sType=VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
            pApplicationInfo=ctypes.pointer(app_info),
            enabledExtensionCount=len(inst_exts),
            ppEnabledExtensionNames=inst_ext_arr,
        )
        if vk.vkCreateInstance(ctypes.byref(inst_info), None, ctypes.byref(self.instance)) != VK_SUCCESS:
            self.destroy()
            return False

        # 2) Ask OpenVR which GPU drives the HMD (fallback to first Vulkan GPU)
        out_dev = ctypes.c_uint64(0)
        get_output_device_fn(ctypes.byref(out_dev), VR_TEXTURE_TYPE_VULKAN, self.instance)
        self.phys_dev = ctypes.c_void_p(out_dev.value)
        if not self.phys_dev.value:
            gpu_cnt = ctypes.c_uint32(1)
            first = ctypes.c_void_p(0)
            vk.vkEnumeratePhysicalDevices(self.instance, ctypes.byref(gpu_cnt), ctypes.byref(first))
            self.phys_dev = first
        if not self.phys_dev.value:
            self.destroy()
            return False

        # 3) Graphics queue family (guaranteed to support transfer)
        fam_cnt = ctypes.c_uint32(0)
        vk.vkGetPhysicalDeviceQueueFamilyProperties(self.phys_dev, ctypes.byref(fam_cnt), None)
        fams = (VkQueueFamilyProperties * fam_cnt.value)()
        vk.vkGetPhysicalDeviceQueueFamilyProperties(self.phys_dev, ctypes.byref(fam_cnt), fams)
        found = False
        for i in range(fam_cnt.value):
            if fams[i].queueFlags & VK_QUEUE_GRAPHICS_BIT:
                self.queue_family = i
                found = True
                break
        if not found:
            self.destroy()
            return False

        # 4) Filter OpenVR-required device extensions
        dev_ext_buf = ctypes.create_string_buffer(4096)
        get_device_exts_fn(self.phys_dev, dev_ext_buf, 4096)
        dev_ext_str = dev_ext_buf.value.decode("utf-8", errors="ignore")
        cnt = ctypes.c_uint32(0)
        vk.vkEnumerateDeviceExtensionProperties(self.phys_dev, None, ctypes.byref(cnt), None)
        avail_dev = (VkExtensionProperties * cnt.value)()
        if cnt.value:
            vk.vkEnumerateDeviceExtensionProperties(self.phys_dev, None, ctypes.byref(cnt), avail_dev)
        avail_dev_set = {e.extensionName.decode("utf-8", errors="ignore") for e in avail_dev}
        dev_exts = [n.encode("utf-8") for n in dev_ext_str.split() if n in avail_dev_set]
        dev_ext_arr = (ctypes.c_char_p * len(dev_exts))(*dev_exts) if dev_exts else None

        prio = ctypes.c_float(1.0)
        q_info = VkDeviceQueueCreateInfo(
            sType=VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
            queueFamilyIndex=self.queue_family,
            queueCount=1,
            pQueuePriorities=ctypes.pointer(prio),
        )
        dev_info = VkDeviceCreateInfo(
            sType=VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
            queueCreateInfoCount=1,
            pQueueCreateInfos=ctypes.pointer(q_info),
            enabledExtensionCount=len(dev_exts),
            ppEnabledExtensionNames=dev_ext_arr,
        )
        if vk.vkCreateDevice(self.phys_dev, ctypes.byref(dev_info), None, ctypes.byref(self.device)) != VK_SUCCESS:
            self.destroy()
            return False
        vk.vkGetDeviceQueue(self.device, self.queue_family, 0, ctypes.byref(self.queue))

        pool_info = VkCommandPoolCreateInfo(
            sType=VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
            flags=VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
            queueFamilyIndex=self.queue_family,
        )
        if (
            vk.vkCreateCommandPool(self.device, ctypes.byref(pool_info), None, ctypes.byref(self.cmd_pool))
            != VK_SUCCESS
        ):
            self.destroy()
            return False

        # 5) Create two double-buffered RGBA8 device-local VkImages
        self.width = width
        self.height = height
        img_info = VkImageCreateInfo(
            sType=VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
            imageType=VK_IMAGE_TYPE_2D,
            format=VK_FORMAT_R8G8B8A8_UNORM,
            extent=VkExtent3D(width, height, 1),
            mipLevels=1,
            arrayLayers=1,
            samples=VK_SAMPLE_COUNT_1_BIT,
            tiling=VK_IMAGE_TILING_OPTIMAL,
            usage=VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT,
            sharingMode=VK_SHARING_MODE_EXCLUSIVE,
            initialLayout=VK_IMAGE_LAYOUT_UNDEFINED,
        )
        for i in range(2):
            if vk.vkCreateImage(self.device, ctypes.byref(img_info), None, ctypes.byref(self.images[i])) != VK_SUCCESS:
                self.destroy()
                return False
            req = VkMemoryRequirements()
            vk.vkGetImageMemoryRequirements(self.device, self.images[i], ctypes.byref(req))
            mem_idx = self._find_mem_type(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)
            if mem_idx is None:
                self.destroy()
                return False
            alloc = VkMemoryAllocateInfo(
                sType=VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                allocationSize=req.size,
                memoryTypeIndex=mem_idx,
            )
            if (
                vk.vkAllocateMemory(self.device, ctypes.byref(alloc), None, ctypes.byref(self.image_mem[i]))
                != VK_SUCCESS
            ):
                self.destroy()
                return False
            vk.vkBindImageMemory(self.device, self.images[i], self.image_mem[i], 0)
            self.image_used[i] = False

        # 6) Persistent host-visible staging buffer
        byte_size = width * height * 4
        buf_info = VkBufferCreateInfo(
            sType=VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
            size=byte_size,
            usage=VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
            sharingMode=VK_SHARING_MODE_EXCLUSIVE,
        )
        if vk.vkCreateBuffer(self.device, ctypes.byref(buf_info), None, ctypes.byref(self.staging_buf)) != VK_SUCCESS:
            self.destroy()
            return False
        req = VkMemoryRequirements()
        vk.vkGetBufferMemoryRequirements(self.device, self.staging_buf, ctypes.byref(req))
        mem_idx = self._find_mem_type(
            req.memoryTypeBits,
            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
        )
        if mem_idx is None:
            self.destroy()
            return False
        alloc = VkMemoryAllocateInfo(
            sType=VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
            allocationSize=req.size,
            memoryTypeIndex=mem_idx,
        )
        if vk.vkAllocateMemory(self.device, ctypes.byref(alloc), None, ctypes.byref(self.staging_mem)) != VK_SUCCESS:
            self.destroy()
            return False
        vk.vkBindBufferMemory(self.device, self.staging_buf, self.staging_mem, 0)
        if vk.vkMapMemory(self.device, self.staging_mem, 0, byte_size, 0, ctypes.byref(self.staging_ptr)) != VK_SUCCESS:
            self.destroy()
            return False

        # 7) Command buffer + fence
        cb_info = VkCommandBufferAllocateInfo(
            sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
            commandPool=self.cmd_pool.value,
            level=VK_COMMAND_BUFFER_LEVEL_PRIMARY,
            commandBufferCount=1,
        )
        if vk.vkAllocateCommandBuffers(self.device, ctypes.byref(cb_info), ctypes.byref(self.cmd_buf)) != VK_SUCCESS:
            self.destroy()
            return False
        f_info = VkFenceCreateInfo(sType=VK_STRUCTURE_TYPE_FENCE_CREATE_INFO)
        if vk.vkCreateFence(self.device, ctypes.byref(f_info), None, ctypes.byref(self.fence)) != VK_SUCCESS:
            self.destroy()
            return False

        log.info(
            "Vulkan overlay uploader ready (%dx%d, %d inst exts, %d dev exts)",
            width, height, len(inst_exts), len(dev_exts),
        )
        return True

    def upload_and_submit(self, overlay_handle: ctypes.c_uint64, rgba_bytes: bytes, set_texture_fn) -> int:
        """Copy RGBA8 pixels to the next VkImage and hand it to OpenVR SetOverlayTexture."""
        if not self.ready:
            return -1
        vk = self._vk
        idx = self._next
        self._next = 1 - idx
        image = self.images[idx]

        expected = self.width * self.height * 4
        if len(rgba_bytes) < expected:
            return -1
        ctypes.memmove(self.staging_ptr.value, rgba_bytes, expected)

        vk.vkResetCommandBuffer(self.cmd_buf, 0)
        begin = VkCommandBufferBeginInfo(
            sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
            flags=VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
        )
        vk.vkBeginCommandBuffer(self.cmd_buf, ctypes.byref(begin))

        subrange = VkImageSubresourceRange(VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1)
        to_dst = VkImageMemoryBarrier(
            sType=VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
            srcAccessMask=VK_ACCESS_TRANSFER_READ_BIT if self.image_used[idx] else 0,
            dstAccessMask=VK_ACCESS_TRANSFER_WRITE_BIT,
            oldLayout=VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL if self.image_used[idx] else VK_IMAGE_LAYOUT_UNDEFINED,
            newLayout=VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
            srcQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,
            dstQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,
            image=image.value,
            subresourceRange=subrange,
        )
        vk.vkCmdPipelineBarrier(
            self.cmd_buf, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
            0, 0, None, 0, None, 1, ctypes.byref(to_dst),
        )

        region = VkBufferImageCopy(
            imageSubresource=VkImageSubresourceLayers(VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1),
            imageOffset=VkOffset3D(0, 0, 0),
            imageExtent=VkExtent3D(self.width, self.height, 1),
        )
        vk.vkCmdCopyBufferToImage(
            self.cmd_buf, self.staging_buf.value, image.value,
            VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, ctypes.byref(region),
        )

        to_src = VkImageMemoryBarrier(
            sType=VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
            srcAccessMask=VK_ACCESS_TRANSFER_WRITE_BIT,
            dstAccessMask=VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_SHADER_READ_BIT,
            oldLayout=VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
            newLayout=VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
            srcQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,
            dstQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,
            image=image.value,
            subresourceRange=subrange,
        )
        vk.vkCmdPipelineBarrier(
            self.cmd_buf, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
            0, 0, None, 0, None, 1, ctypes.byref(to_src),
        )
        vk.vkEndCommandBuffer(self.cmd_buf)

        cb_arr = (ctypes.c_void_p * 1)(self.cmd_buf)
        submit = VkSubmitInfo(
            sType=VK_STRUCTURE_TYPE_SUBMIT_INFO,
            commandBufferCount=1,
            pCommandBuffers=ctypes.cast(cb_arr, ctypes.c_void_p),
        )
        vk.vkResetFences(self.device, 1, ctypes.byref(self.fence))
        if vk.vkQueueSubmit(self.queue, 1, ctypes.byref(submit), self.fence.value) != VK_SUCCESS:
            return -1
        if vk.vkWaitForFences(self.device, 1, ctypes.byref(self.fence), 1, 1_000_000_000) != VK_SUCCESS:
            return -1
        self.image_used[idx] = True

        vk_data = VRVulkanTextureData_t(
            m_nImage=image.value,
            m_pDevice=self.device.value,
            m_pPhysicalDevice=self.phys_dev.value,
            m_pInstance=self.instance.value,
            m_pQueue=self.queue.value,
            m_nQueueFamilyIndex=self.queue_family,
            m_nWidth=self.width,
            m_nHeight=self.height,
            m_nFormat=VK_FORMAT_R8G8B8A8_UNORM,
            m_nSampleCount=1,
        )
        tex = VRTexture_t(
            handle=ctypes.addressof(vk_data),
            eType=VR_TEXTURE_TYPE_VULKAN,
            eColorSpace=VR_COLOR_SPACE_GAMMA,
        )
        return int(set_texture_fn(overlay_handle, ctypes.byref(tex)))

    def destroy(self) -> None:
        vk = self._vk
        if vk is None:
            return
        if self.device.value:
            vk.vkDeviceWaitIdle(self.device)
            if self.fence.value:
                vk.vkDestroyFence(self.device, self.fence.value, None)
            if self.cmd_buf.value and self.cmd_pool.value:
                vk.vkFreeCommandBuffers(self.device, self.cmd_pool.value, 1, ctypes.byref(self.cmd_buf))
            if self.staging_ptr.value and self.staging_mem.value:
                vk.vkUnmapMemory(self.device, self.staging_mem.value)
            if self.staging_buf.value:
                vk.vkDestroyBuffer(self.device, self.staging_buf.value, None)
            if self.staging_mem.value:
                vk.vkFreeMemory(self.device, self.staging_mem.value, None)
            for i in range(2):
                if self.images[i].value:
                    vk.vkDestroyImage(self.device, self.images[i].value, None)
                if self.image_mem[i].value:
                    vk.vkFreeMemory(self.device, self.image_mem[i].value, None)
                self.images[i] = ctypes.c_uint64(0)
                self.image_mem[i] = ctypes.c_uint64(0)
                self.image_used[i] = False
            if self.cmd_pool.value:
                vk.vkDestroyCommandPool(self.device, self.cmd_pool.value, None)
            vk.vkDestroyDevice(self.device, None)
        if self.instance.value:
            vk.vkDestroyInstance(self.instance, None)
        self.instance = ctypes.c_void_p(0)
        self.phys_dev = ctypes.c_void_p(0)
        self.device = ctypes.c_void_p(0)
        self.queue = ctypes.c_void_p(0)
        self.cmd_pool = ctypes.c_uint64(0)
        self.staging_buf = ctypes.c_uint64(0)
        self.staging_mem = ctypes.c_uint64(0)
        self.staging_ptr = ctypes.c_void_p(0)
        self.cmd_buf = ctypes.c_void_p(0)
        self.fence = ctypes.c_uint64(0)
        self._vk = None
