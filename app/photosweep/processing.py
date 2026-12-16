"""Choose bounded CPU work and a local model device."""
import os
import time

import numpy as np

GPU = 'DmlExecutionProvider'
CPU = 'CPUExecutionProvider'
MIB = 1024 * 1024


def cpu_count():
    if hasattr(os, 'sched_getaffinity'):
        return max(1, len(os.sched_getaffinity(0)))
    return os.cpu_count() or 1


def available_memory():
    if os.name == 'nt':
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ('total', 'available', 'page_total',
                    'page_available', 'virtual_total', 'virtual_available', 'extended')]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            # Windows can refuse allocations when its remaining commit limit
            # is lower than the free physical memory.
            return min(status.available, status.page_available)
    elif hasattr(os, 'sysconf'):
        try:
            return os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
        except (ValueError, OSError):
            pass
    return 4 * 1024 * MIB


def image_workers(requested):
    cores = cpu_count()
    automatic = 4 if os.name == 'nt' else 8
    desired = cores if requested < 0 else requested or min(automatic, max(1, cores - 2))
    # A large phone photo needs far more working memory than its JPEG size.
    # Keep room for the catalogue, image decoding and the operating system.
    memory_limit = max(1, (available_memory() - 512*MIB) // (512*MIB))
    return max(1, min(16, cores, desired, memory_limit))


class ModelSession:
    def __init__(self, path, threads, device='auto'):
        import onnxruntime as ort

        self.ort = ort
        self.path = str(path)
        self.threads = max(1, threads)
        self.device = device
        self.gpu = False
        self.notice = ''
        self.test_speed = False
        if device != 'cpu' and GPU in ort.get_available_providers():
            try:
                self.session = self.open_session(True)
                self.gpu = True
                self.test_speed = device == 'auto'
            except Exception:
                self.notice = 'Graphics device could not start. Using CPU.'
        if not self.gpu:
            self.session = self.open_session(False)
            if device == 'gpu' and not self.notice:
                self.notice = 'Graphics processing unavailable. Using CPU.'

    @property
    def backend(self):
        return 'GPU' if self.gpu else 'CPU'

    def open_session(self, gpu):
        options = self.ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = min(2, self.threads) if gpu else self.threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        providers = [CPU]
        if gpu:
            options.enable_mem_pattern = False
            options.execution_mode = self.ort.ExecutionMode.ORT_SEQUENTIAL
            providers.insert(0, (GPU, {'performance_preference': 'high_performance', 'device_filter': 'gpu'}))
        session = self.ort.InferenceSession(self.path, options, providers=providers)
        session.disable_fallback()
        if gpu and GPU not in session.get_providers():
            raise RuntimeError('The graphics device could not run this model')
        return session

    @staticmethod
    def evaluate(session, array):
        return session.run(None, {session.get_inputs()[0].name: array})

    def run(self, array):
        if not self.gpu:
            return self.evaluate(self.session, array)
        try:
            first = self.evaluate(self.session, array)
            if not self.test_speed:
                return first
            self.test_speed = False
            start = time.perf_counter()
            gpu_result = self.evaluate(self.session, array)
            gpu_time = time.perf_counter() - start
        except Exception as exc:
            # ONNX Runtime's device errors use several native exception types.
            self.notice = f'Graphics processing stopped. Using CPU. ({exc})'
            self.gpu = False
            self.session = self.open_session(False)
            return self.evaluate(self.session, array)

        cpu = self.open_session(False)
        self.evaluate(cpu, array)
        start = time.perf_counter()
        cpu_result = self.evaluate(cpu, array)
        cpu_time = time.perf_counter() - start
        agrees = len(gpu_result) == len(cpu_result) and all(
            a.shape == b.shape and np.allclose(a, b, rtol=.002, atol=.0002)
            for a, b in zip(gpu_result, cpu_result))
        if not agrees or gpu_time >= cpu_time:
            self.gpu = False
            self.session = cpu
            self.notice = ('CPU was faster in the model check.' if agrees
                           else 'Using CPU to keep model results consistent.')
            return cpu_result
        return gpu_result
