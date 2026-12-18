/* btrc-native-justification: abi — the ARC thread record embeds collector queue records by value, and cycles.c addresses its fields until ARC moves them into a ThreadLocal provider. */
/* Exception state lives in ErrorPolicy.btrc and the ARC thread callbacks
 * in ThreadPolicy.btrc. */
/* btrc-runtime-helper:begin __btrc_tls_state */
/* One thread-local record for ARC bookkeeping. */
typedef struct {
    int arc_topology_depth;
    int arc_draining;
    int arc_stripe;
    unsigned int arc_bias_tag;
    unsigned int arc_bias_tick;
    void* arc_bias_ctx;
    BtrcCycleQueue arc_deferred;
    BtrcCycleQueue arc_retired;
    void* arc_incoming_free;
    int arc_incoming_free_count;
    BtrcCycleBatch abandon;
} __btrc_tls_record;
#ifdef BTRC_SINGLE_THREADED
static __btrc_tls_record __btrc_tls;
#else
static _Thread_local __btrc_tls_record __btrc_tls;
#endif
/* btrc-runtime-helper:end __btrc_tls_state */
