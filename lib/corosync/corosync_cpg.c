#include <stdlib.h>
#include <unistd.h>
#include <string.h>
#include <sys/uio.h>

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <corosync/cpg.h>
#include <corosync/quorum.h>
#include <corosync/cmap.h>

#define CHECK_RETURN_PYTHON_ERROR(errcode, report) \
do if (errcode != CS_OK) { \
    PyErr_Format(py_cpg_error, "%s(): returned error %d (%s)", report, errcode, cs_strerror(errcode)); \
    return NULL; \
} while (0)

#define MAX_TRIES 100
#define RETRY_SLEEP 10000
/* Note usleep() returns 0 or -1 so that last comparison is always true.
 * If usleep() should not be called the earlier comparisons will have short-circuited
 * out */
# define CS_RETRY(expr) \
  (__extension__                                                         \
    ({ int __result, __count = 0;                                        \
       do { __result = (int) (expr); __count++; }                   \
       while (__result == CS_ERR_TRY_AGAIN && __count < MAX_TRIES && usleep(RETRY_SLEEP) < 1);      \
       __result; }))

/* This is where we keep the error, when there is one */
static PyObject *py_cpg_error;


/***************************************************************/
/* We need a place to keep the python functions which are going
 * to be callbacks for a particular CPG handle. We support an
 * unlimited number of handles here, though in reality there will
 * usually not be very many in the same instance. When we do allocate,
 * we do so in chunks of PY_CALLBACK_ALLOC_BLOCK entries */
/***************************************************************/
#define PY_CALLBACK_ALLOC_BLOCK 10
#define PY_CALLBACK_FREE_HANDLE -1
typedef struct {
    cpg_handle_t handle;
    PyObject *callback_set;
} py_cpg_callbacks_t;

static py_cpg_callbacks_t *py_cpg_callbacks = NULL;
static int py_cpg_callbacks_count = 0;

static int _find_callback_set(cpg_handle_t handle)
{
    int i;

    for (i=0; i < py_cpg_callbacks_count; i++) {
        if (py_cpg_callbacks[i].handle == handle)
            return i;
    }
    return -1;
}

/* ---------------------------------------------------------- */
static int py_cpg_add_callback_set(cpg_handle_t handle, PyObject *callback_set)
{
    int free_callback;

    free_callback = _find_callback_set(PY_CALLBACK_FREE_HANDLE);
    if (free_callback < 0) {
        int i;

        /* First time through, or we couldn't find a free one. Allocate some callbacks and mark them unused */
        py_cpg_callbacks = realloc(py_cpg_callbacks, (py_cpg_callbacks_count + PY_CALLBACK_ALLOC_BLOCK) * sizeof (py_cpg_callbacks_t));
        if (py_cpg_callbacks == NULL) {
            PyErr_NoMemory();
            goto fail;
        }
        for (i=py_cpg_callbacks_count; i < py_cpg_callbacks_count + PY_CALLBACK_ALLOC_BLOCK; i++) {
            py_cpg_callbacks[i].handle = PY_CALLBACK_FREE_HANDLE;
        }
        /* We know the first one's free */
        free_callback = py_cpg_callbacks_count;
        py_cpg_callbacks_count += PY_CALLBACK_ALLOC_BLOCK;
    }
    py_cpg_callbacks[free_callback].handle = handle;
    py_cpg_callbacks[free_callback].callback_set = callback_set;
    return 0;

fail:
    return -1;
}

/* ---------------------------------------------------------- */
static void py_cpg_remove_callback_set(cpg_handle_t handle)
{
    int cbs = _find_callback_set(handle);

    if (cbs >= 0) {
        py_cpg_callbacks[cbs].handle = PY_CALLBACK_FREE_HANDLE;
    }
}

/* ---------------------------------------------------------- */
static PyObject *py_cpg_find_callback_set(cpg_handle_t handle)
{
    int cbs = _find_callback_set(handle);

    if (cbs >= 0) {
        return py_cpg_callbacks[cbs].callback_set;
    }
    return NULL;
}

/***************************************************************/
/* Callbacks from Corosync, to be passed on to the Python code */
/***************************************************************/

/* ---------------------------------------------------------- */
static void py_cpg_deliver_fn(cpg_handle_t handle,
                  const struct cpg_name *group_name,
                  uint32_t nodeid,
                  uint32_t pid,
                  void *msg,
                  size_t msg_len)
{
    PyObject *PYcallbacks, *PYname, *PYaddr, *PYmessage, *PYmethod, *PYret;

    PYcallbacks = py_cpg_find_callback_set(handle);
    if (PYcallbacks == NULL) goto fail;

    PYname = PyUnicode_FromStringAndSize(group_name->value, group_name->length);
    if (PYname == NULL) goto fail;

    PYaddr = PyTuple_New(3);
    if (PYaddr == NULL) goto fail_name;

    PyTuple_SET_ITEM(PYaddr, 0, PyLong_FromLong(nodeid));
    PyTuple_SET_ITEM(PYaddr, 1, PyLong_FromLong(pid));
    PyTuple_SET_ITEM(PYaddr, 2, PyLong_FromLong(0));

    PYmessage = PyBytes_FromStringAndSize(msg, msg_len);
    if (PYmessage == NULL) goto fail_addr;

    PYmethod = PyUnicode_FromString("_deliver_fn");
    if (PYmethod == NULL) goto fail_message;


    PYret = PyObject_CallMethodObjArgs(PYcallbacks, PYmethod, PYname, PYaddr, PYmessage, NULL);
    if (PYret) Py_DECREF(PYret);


    Py_DECREF(PYmethod);
fail_message:
    Py_DECREF(PYmessage);
fail_addr:
    Py_DECREF(PYaddr);
fail_name:
    Py_DECREF(PYname);
fail:
    return;
}

static void py_cpg_confchg_fn(cpg_handle_t handle, const struct cpg_name *group_name,
                                const struct cpg_address *member_list, size_t member_list_entries,
                                const struct cpg_address *left_list, size_t left_list_entries,
                                const struct cpg_address *joined_list, size_t joined_list_entries)
{
    size_t i;
    PyObject *PYcallbacks, *PYname, *PYmembers, *PYaddr, *PYleft, *PYjoined, *PYmethod, *PYret;

    PYcallbacks = py_cpg_find_callback_set(handle);
    if (PYcallbacks == NULL) goto fail;

    PYname = PyUnicode_FromStringAndSize(group_name->value, group_name->length);
    if (PYname == NULL) goto fail;

    PYmembers = PyList_New(member_list_entries);
    if (PYmembers == NULL) goto fail_name;
    for (i=0; i < member_list_entries; i++)
    {
        /* Create a tuple */
        PYaddr = PyTuple_New(3);
        /* Successfully created tuples are on the PYmembers list and so the
         * Py_DECREF() of the list will get them */
        if (PYaddr == NULL) goto fail_members;

        PyTuple_SET_ITEM(PYaddr, 0, PyLong_FromLong(member_list[i].nodeid));
        PyTuple_SET_ITEM(PYaddr, 1, PyLong_FromLong(member_list[i].pid));
        PyTuple_SET_ITEM(PYaddr, 2, PyLong_FromLong(member_list[i].reason));
        /* PyList_SET_ITEM() steals the reference of PYaddr and does not increment
         * it, so no need to do a Py_DECREF() here. It will get cleaned when the
         * list is cleaned */
        PyList_SET_ITEM(PYmembers, i, PYaddr);
    }

    PYleft = PyList_New(left_list_entries);
    if (PYleft == NULL) goto fail_members;
    for (i=0; i < left_list_entries; i++)
    {
        PYaddr = PyTuple_New(3);
        if (PYaddr == NULL) goto fail_left;

        PyTuple_SET_ITEM(PYaddr, 0, PyLong_FromLong(left_list[i].nodeid));
        PyTuple_SET_ITEM(PYaddr, 1, PyLong_FromLong(left_list[i].pid));
        PyTuple_SET_ITEM(PYaddr, 2, PyLong_FromLong(left_list[i].reason));
        PyList_SET_ITEM(PYleft, i, PYaddr);
    }

    PYjoined = PyList_New(joined_list_entries);
    if (PYjoined == NULL) goto fail_left;
    for (i=0; i < joined_list_entries; i++)
    {
        PYaddr = PyTuple_New(3);
        if (PYaddr == NULL) goto fail_joined;

        PyTuple_SET_ITEM(PYaddr, 0, PyLong_FromLong(joined_list[i].nodeid));
        PyTuple_SET_ITEM(PYaddr, 1, PyLong_FromLong(joined_list[i].pid));
        PyTuple_SET_ITEM(PYaddr, 2, PyLong_FromLong(joined_list[i].reason));
        PyList_SET_ITEM(PYjoined, i, PYaddr);
    }

    PYmethod = PyUnicode_FromString("_confchg_fn");
    if (PYmethod == NULL) goto fail_joined;

    PYret = PyObject_CallMethodObjArgs(PYcallbacks, PYmethod, PYname, PYmembers, PYleft, PYjoined, NULL);
    if (PYret) Py_DECREF(PYret);

    Py_DECREF(PYmethod);
fail_joined:
    Py_DECREF(PYjoined);
fail_left:
    Py_DECREF(PYleft);
fail_members:
    Py_DECREF(PYmembers);
fail_name:
    Py_DECREF(PYname);
fail:
    return;
}

/**************************************************************************/
/* Wrappers for Corosync library functions, to be called from Python code */
/**************************************************************************/

static PyObject *py_cpg_initialize(PyObject *self, PyObject *args)
{
    int ret;
    cpg_handle_t handle;
    cpg_callbacks_t callbacks;
    PyObject *PYhandle, *PYcallbacks;

    if (!PyArg_ParseTuple(args, "O", &PYcallbacks))
        return NULL;

    callbacks.cpg_deliver_fn = py_cpg_deliver_fn;
    callbacks.cpg_confchg_fn = py_cpg_confchg_fn;

    ret = CS_RETRY(cpg_initialize(&handle, &callbacks));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_initialize");

    if (py_cpg_add_callback_set(handle, PYcallbacks) < 0)
        return NULL;

    PYhandle = PyLong_FromUnsignedLongLong(handle);
    return PYhandle;
}

static PyObject *py_cpg_finalize(PyObject *self, PyObject *args)
{
    int ret;
    cpg_handle_t handle;

    if (!PyArg_ParseTuple(args, "l", &handle))
        return NULL;

    ret = CS_RETRY(cpg_finalize(handle));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_finalize");

    py_cpg_remove_callback_set(handle);

    Py_INCREF(Py_None);
    return Py_None;
}

static PyObject *py_cpg_join(PyObject *self, PyObject *args)
{
    char *name;
    long int length, ret;
    cpg_handle_t handle;
    struct cpg_name group_name;

    if (!PyArg_ParseTuple(args, "Ks", &handle, &name))
        return NULL;

    length = strlen(name);
    if (length > CPG_MAX_NAME_LENGTH) {
        PyErr_Format(py_cpg_error, "Group name exceeds max (len: %d, maxlen: %d)", length, CPG_MAX_NAME_LENGTH);
        return NULL;
    }
    group_name.length = length;
    memcpy(group_name.value, name, length);

    ret = CS_RETRY(cpg_join(handle, &group_name));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_join");

    Py_INCREF(Py_None);
    return Py_None;
}

static PyObject *py_cpg_leave(PyObject *self, PyObject *args)
{
    char *name;
    int length, ret;
    cpg_handle_t handle;
    struct cpg_name group_name;

    if (!PyArg_ParseTuple(args, "Ks", &handle, &name))
        return NULL;

    length = strlen(name);
    if (length > CPG_MAX_NAME_LENGTH) {
        PyErr_Format(py_cpg_error, "Group name exceeds max (len: %d, maxlen: %d)", length, CPG_MAX_NAME_LENGTH);
        return NULL;
    }
    group_name.length = length;
    memcpy(group_name.value, name, length);

    ret = CS_RETRY(cpg_leave(handle, &group_name));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_leave");

    Py_INCREF(Py_None);
    return Py_None;
}

static PyObject *py_cpg_dispatch_all(PyObject *self, PyObject *args)
{
    int ret;
    cpg_handle_t handle;

    if (!PyArg_ParseTuple(args, "K", &handle))
        return NULL;

    ret = CS_RETRY(cpg_dispatch(handle, CS_DISPATCH_ALL));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_dispatch_all");

    Py_INCREF(Py_None);
    return Py_None;
}

static PyObject *py_cpg_fd_get(PyObject *self, PyObject *args)
{
    int fd, ret;
    cpg_handle_t handle;

    if (!PyArg_ParseTuple(args, "K", &handle))
        return NULL;

    ret = CS_RETRY(cpg_fd_get(handle, &fd));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_fd_get");

    return PyLong_FromLong(fd);
}

static PyObject *py_cpg_mcast_joined(PyObject *self, PyObject *args)
{
    int ret;
    void *data;
    size_t length;
    cpg_handle_t handle;
    cpg_guarantee_t guarantee;
    struct iovec iov;

    if (!PyArg_ParseTuple(args, "Kis#", &handle, &guarantee, &data, &length))
        return NULL;

    iov.iov_base = data;
    iov.iov_len = length;

    ret = CS_RETRY(cpg_mcast_joined(handle, guarantee, &iov, 1));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_mcast_joined");

    Py_INCREF(Py_None);
    return Py_None;
}

/**************************************************************************/
/* Convenience methods, not strictly CPG related but handy                */
/**************************************************************************/
static PyObject *py_cpg_quorum_get(PyObject *self, PyObject *args)
{
    quorum_handle_t q_handle;
    quorum_callbacks_t q_callbacks;
    uint32_t quorum_type;
    int is_quorate;
    int ret;

    q_callbacks.quorum_notify_fn = NULL;
    quorum_type = QUORUM_FREE;
    if (CS_RETRY(quorum_initialize(&q_handle, &q_callbacks, &quorum_type)) != CS_OK) {
        PyErr_Format(py_cpg_error, "Cannot initialize QUORUM service");
        return NULL;
    }

    ret = CS_RETRY(quorum_getquorate(q_handle, &is_quorate));
    /* Always want to finalize, whether this worked or not */
    quorum_finalize(q_handle);
    CHECK_RETURN_PYTHON_ERROR(ret, "quorum_getquorate");

    if (is_quorate) Py_RETURN_TRUE;
    Py_RETURN_FALSE;
}

static PyObject *py_cpg_local_get(PyObject *self, PyObject *args)
{
    cpg_handle_t handle;
    unsigned int node_id;
    int ret;

    if (!PyArg_ParseTuple(args, "K", &handle)) goto fail;
    ret = CS_RETRY(cpg_local_get(handle, &node_id));
    CHECK_RETURN_PYTHON_ERROR(ret, "cpg_local_get");

    return PyLong_FromUnsignedLong(node_id);

fail:
    Py_INCREF(Py_None);
    return Py_None;
}

#define PYERR_FORMAT_CMAP(func, key, errcode) \
do { \
    PyErr_Format(py_cpg_error, "%s(%s): returned error %d (%s)", func, key, errcode, cs_strerror(errcode)); \
} while (0);

static PyObject *py_cmap_get(PyObject *self, PyObject *args)
{
    cmap_handle_t       handle;
    cs_error_t          err;
    char                *keyname;
    size_t              value_len, bin_len;
    cmap_value_types_t  type;
    union {
        char                *string;
        char                *binary;
        int8_t              i8;
        uint8_t             u8;
        int16_t             i16;
        uint16_t            u16;
        int32_t             i32;
        uint32_t            u32;
        int64_t             i64;
        uint64_t            u64;
        float               flt;
        double              dbl;
    } val;
    PyObject            *PYretval;

    if (!PyArg_ParseTuple(args, "s", &keyname))
        return NULL;

    err = cmap_initialize(&handle);
    if (err != CS_OK) {
        PyErr_Format(py_cpg_error, "Cannot initialize CMAP service: %d (%s)");
        goto fail;
    }
    /* cmap_get() with a NULL value pointer will just get us length and type */
    err = cmap_get(handle, keyname, NULL, &value_len, &type);
    if (err != CS_OK) {
        PYERR_FORMAT_CMAP("cmap_get", keyname, err)
        goto fail_handle;
    }

    /* Now we know the type and length of the key */
    switch (type) {
        case CMAP_VALUETYPE_INT8:
            err = cmap_get_int8(handle, keyname, &val.i8);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_int8", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromLong(val.i8);
            break;
        case CMAP_VALUETYPE_INT16:
            err = cmap_get_int16(handle, keyname, &val.i16);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_int16", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromLong(val.i16);
            break;
        case CMAP_VALUETYPE_INT32:
            err = cmap_get_int32(handle, keyname, &val.i32);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_int32", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromLong(val.i32);
            break;
        case CMAP_VALUETYPE_INT64:
            err = cmap_get_int64(handle, keyname, &val.i64);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_int64", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromLongLong(val.i64);
            break;
        case CMAP_VALUETYPE_UINT8:
            err = cmap_get_uint8(handle, keyname, &val.u8);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_uint8", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromUnsignedLong(val.u8);
            break;
        case CMAP_VALUETYPE_UINT16:
            err = cmap_get_uint16(handle, keyname, &val.u16);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_uint16", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromUnsignedLong(val.u16);
            break;
        case CMAP_VALUETYPE_UINT32:
            err = cmap_get_uint32(handle, keyname, &val.u32);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_uint32", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromUnsignedLong(val.u32);
            break;
        case CMAP_VALUETYPE_UINT64:
            err = cmap_get_uint64(handle, keyname, &val.u64);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_uint64", keyname, err)
                goto fail_handle;
            }
            PYretval = PyLong_FromUnsignedLongLong(val.u64);
            break;
        case CMAP_VALUETYPE_FLOAT:
            err = cmap_get_float(handle, keyname, &val.flt);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_float", keyname, err)
                goto fail_handle;
            }
            PYretval = PyFloat_FromDouble(val.flt);
            break;
        case CMAP_VALUETYPE_DOUBLE:
            err = cmap_get_double(handle, keyname, &val.dbl);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_double", keyname, err)
                goto fail_handle;
            }
            PYretval = PyFloat_FromDouble(val.dbl);
            break;
        case CMAP_VALUETYPE_STRING:
            /* cmap_get_string() will malloc() the string for us. We need to free() it ourselves */
            err = cmap_get_string(handle, keyname, &val.string);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get_string", keyname, err)
                goto fail_handle;
            }
            /* cmap_get_string() gives us a C-style null-terminated string */
            PYretval = PyUnicode_FromString(val.string);
            free(val.string);
            break;
        case CMAP_VALUETYPE_BINARY:
            /* To keep our copy in case cmap_get() messes with it later */
            bin_len = value_len;
            val.binary = malloc(bin_len);
            if (val.binary == NULL) {
                PyErr_Format(py_cpg_error, "cmap_get(%s): out of memory", keyname);
                goto fail_handle;
            }
            err = cmap_get(handle, keyname, val.binary, &value_len, NULL);
            if (err != CS_OK) {
                PYERR_FORMAT_CMAP("cmap_get", keyname, err)
                free(val.binary);
                goto fail_handle;
            }
            PYretval = PyBytes_FromStringAndSize(val.binary, bin_len);
            free(val.binary);
            break;
        default:
            PyErr_Format(py_cpg_error, "cmap_get(%s): unknown type %d", keyname, type);
            goto fail_handle;
    }
    cmap_finalize(handle);
    return PYretval;

fail_handle:
    cmap_finalize(handle);
fail:
    return NULL;
}

/**************************************************************************/
/* Set up constants and methods required by Python C interface            */
/**************************************************************************/

typedef struct
{
    const char *name;
    int value;
} py_cpg_constant_t;

static py_cpg_constant_t py_cpg_constants[] =
{
    { "REASON_JOIN", CPG_REASON_JOIN },
    { "REASON_LEAVE", CPG_REASON_LEAVE },
    { "REASON_NODEUP", CPG_REASON_NODEUP },
    { "REASON_NODEDOWN", CPG_REASON_NODEDOWN },
    { "DISPATCH_ONE", CS_DISPATCH_ONE },
    { "DISPATCH_ALL", CS_DISPATCH_ALL },
    { "DISPATCH_BLOCKING", CS_DISPATCH_BLOCKING },
    { "TYPE_UNORDERED", CPG_TYPE_UNORDERED },
    { "TYPE_FIFO", CPG_TYPE_FIFO },
    { "TYPE_AGREED", CPG_TYPE_AGREED },
    { "TYPE_SAFE", CPG_TYPE_SAFE },
    { NULL, 0 }
};

typedef struct
{
    int code;
    const char *name;
} py_cpg_error_t;

static PyMethodDef CPGMethods[] = {
    { "initialize", (PyCFunction) py_cpg_initialize, METH_VARARGS },
    { "finalize", (PyCFunction) py_cpg_finalize, METH_VARARGS },
    { "join", (PyCFunction) py_cpg_join, METH_VARARGS },
    { "leave", (PyCFunction) py_cpg_leave, METH_VARARGS },
    { "fd_get", (PyCFunction) py_cpg_fd_get, METH_VARARGS },
    { "dispatch_all", (PyCFunction) py_cpg_dispatch_all, METH_VARARGS },
    { "mcast_joined", (PyCFunction) py_cpg_mcast_joined, METH_VARARGS },
    { "get_quorate", (PyCFunction) py_cpg_quorum_get, METH_VARARGS },
    { "local_get", (PyCFunction) py_cpg_local_get, METH_VARARGS },
    { "cmap_get", (PyCFunction) py_cmap_get, METH_VARARGS },
    {NULL, NULL, 0, NULL}
};


static struct PyModuleDef corosync_cpg =
{
    PyModuleDef_HEAD_INIT,
    "corosync_cpg",
    "Python interface for Corosync CPG",
    -1,         /* We keep all our state in globals */
    CPGMethods
};

/*
 * Module initialization function
 */

PyMODINIT_FUNC PyInit_corosync_cpg(void)
{
    int i;
    PyObject *PYmodule, *PYdict;

    PYmodule = PyModule_Create(&corosync_cpg);
    if (PYmodule == NULL) goto fail;

    PYdict = PyModule_GetDict(PYmodule);

    py_cpg_error = PyErr_NewException("corosync.cpg.Error", NULL, NULL);
    PyDict_SetItemString(PYdict, "Error", py_cpg_error);

    for (i=0; py_cpg_constants[i].name != NULL; i++)
    {
        PyDict_SetItem(PYdict, PyUnicode_FromString(py_cpg_constants[i].name),
                       PyLong_FromLong(py_cpg_constants[i].value));
    }
    return PYmodule;

fail:
    return NULL;
}
