"""One nonblocking TCP connect per permit. No payload, DNS or work on import."""
import errno
import select
import socket

NETWORK = {getattr(errno,k) for k in ('ENETUNREACH','EHOSTUNREACH','ENETDOWN','EHOSTDOWN','ECONNRESET','ECONNABORTED') if hasattr(errno,k)}
LOCAL = {getattr(errno,k) for k in ('EACCES','EPERM','EADDRNOTAVAIL','EADDRINUSE','EMFILE','ENFILE','ENOBUFS','ENOMEM','EAFNOSUPPORT','EINVAL') if hasattr(errno,k)}
PENDING = {errno.EINPROGRESS,errno.EWOULDBLOCK,errno.EALREADY,errno.EINTR}


def classify(number):
    if number == 0:return 'connected'
    if number == errno.ECONNREFUSED:return 'refused'
    if number in (errno.ETIMEDOUT,errno.EAGAIN):return 'timeout'
    if number in NETWORK:return 'network_error'
    if number in LOCAL:return 'local_error'
    return 'unclassified_error'


class MonitoringSocket:
    def __init__(self, *, socket_factory=None, select_ready=None):
        self.factory = socket_factory or socket.socket
        self.select_ready = select_ready or select.select
        self.raw = None
        self.used = self.closed = False

    def connect(self, context):
        if self.used or self.closed:raise RuntimeError('MON_SOCKET_SPENT')
        self.used = True
        def stop():
            if context.cancelled.is_set():return 'cancelled'
            if context.clock.monotonic() >= context.deadline:return 'timeout'
            return None
        value = stop()
        if value:return value
        try:
            self.raw = self.factory(socket.AF_INET,socket.SOCK_STREAM)
            self.raw.setblocking(False)
            value = stop()
            if value:return value
            number = self.raw.connect_ex((context.endpoint.ipv4,context.endpoint.port))
            while number in PENDING:
                value = stop()
                if value:return value
                _,w,x = self.select_ready([], [self.raw], [self.raw],
                                         min(.05,max(0,context.deadline-context.clock.monotonic())))
                if w or x:number = self.raw.getsockopt(socket.SOL_SOCKET,socket.SO_ERROR)
            value = classify(number)
        except (TimeoutError,socket.timeout):value = 'timeout'
        except OSError as error:value = classify(error.errno)
        return stop() or value

    def close(self):
        if self.closed:return
        if self.raw is not None:self.raw.close()
        self.closed = True
