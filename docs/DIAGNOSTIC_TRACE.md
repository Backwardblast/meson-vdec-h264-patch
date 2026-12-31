# Diagnostic Trace & `async_drain` Analysis (`meson-vdec` 6.6.163-ophub)

## 1. Instrumentation Patch (`diag-trace.patch`)

Изолированный диагностический патч поверх `meson-vdec-cacheable-eos.patch` в `vdec-src-diag/` (функциональная логика декодера, EOS state machine и `vdec-src-patched/` не изменены).

### Формат событий
Все события выводятся через макросы `VDEC_DIAG` / `VDEC_DIAG_RL` (`vdec.h`):
```text
VDEC_DIAG[<ktime_ns>] sess=<ptr> stop=<should_stop> esq=<esparser_queued_bufs> eos=<eos_state> out=<src_ready>: <EVENT> ...
```

### Покрытые события (14 шт.)
1. `STOP_RECEIVED` — `vdec_decoder_cmd()` при `V4L2_DEC_CMD_STOP` (всегда)
2. `OUTPUT_QUEUE_COUNT` — `vdec_decoder_cmd()` при `STOP` (всегда) и `esparser_queue_all_src()` (ratelimited при `!should_stop`, всегда при `should_stop`)
3. `EOS_SEQUENCE_QUEUED` — `vdec_decoder_cmd()` после `esparser_queue_eos()` + `vdec_wait_inactive()` (всегда)
4. `ESPARSER_QUEUE_WORK_ENTER` — `esparser_queue_all_src()` (`VDEC_DIAG_RL`)
5. `ESPARSER_QUEUE_WORK_BREAK` — `esparser_queue_all_src()` при `sess->should_stop` (всегда) или `esparser_queue() < 0` (`VDEC_DIAG_RL`)
6. `ESPARSER_PACKET_SUBMITTED` — `esparser_queue()` только при `sess->should_stop`
7. `ESPARSER_QUEUED_BUFS_INC` — `esparser_queue()` после `atomic_inc(&sess->esparser_queued_bufs)` (`VDEC_DIAG_RL`)
8. `ESPARSER_QUEUED_BUFS_DEC` — `amvdec_dst_buf_done()` и `amvdec_dst_buf_done_offset()` после `atomic_dec` (`VDEC_DIAG_RL`)
9. `OFFSET_MATCH` — `amvdec_dst_buf_done_offset()` при `match != NULL` (`VDEC_DIAG_RL`)
10. `OFFSET_MISS` — `amvdec_dst_buf_done_offset()` при `!match` (всегда)
11. `DST_BUF_DONE` — `dst_buf_done()` (`VDEC_DIAG_RL`: каждый кадр при `should_stop`, ratelimited до `STOP`)
12. `EOS_STATE_TRANSITION` — `NONE->PENDING` (`dst_buf_done`), `PENDING->LAST_CLAIMED` / `LAST_CLAIMED->PENDING` (`amvdec_dst_buf_done_empty_last_locked`), `LAST_CLAIMED->SENT` (`amvdec_signal_eos_locked`) (всегда)
13. `LAST_BUFFER_DONE` — перед `v4l2_m2m_last_buffer_done()` в `amvdec_dst_buf_done_empty_last_locked()` и `dst_buf_done()` (`STATUS_NEEDS_RESUME`) (всегда)
14. `EOS_EVENT_SENT` — в `amvdec_signal_eos_locked()` после `v4l2_event_queue_fh()` (всегда)

### Проверка безопасности instrumentation
- **Sleeping functions под spinlock:** отсутствуют (`dev_info` / `dev_info_ratelimited` не спят; `v4l2_m2m_num_src_bufs_ready()` берёт и отпускает `out_q_ctx.rdy_spinlock`, порядок `eos_lock -> rdy_spinlock` уже соблюдается в `amvdec_dst_buf_done_empty_last_locked()`).
- **Threaded IRQ context (`vdec_threaded_isr`):** `dev_info`, `ktime_get_ns()`, `READ_ONCE()`, `atomic_read()` безопасны.
- **Функциональная логика:** не изменена ни одна ветка условий, тайминги и возвращаемые значения.
- **Сборка:** clean build против `headers-6.6.163-ophub` завершён с `exit 0` (`build_diag.log`), `vermagic: 6.6.163-ophub SMP mod_unload aarch64`.

---

## 2. Сравнение текущего `STOP` и `async_drain` (`ray38080289/meson-sm1-codecs`)

| Аспект | Текущий `meson-vdec` (6.6.163 + EOS patch) | `async_drain` в `meson-sm1-codecs` |
|---|---|---|
| `vdec_decoder_cmd(STOP)` | Сразу ставит `sess->should_stop = 1`, `v4l2_m2m_mark_stopped()`, шлёт `esparser_queue_eos()`, ждёт `vdec_wait_inactive()` | Если `async_drain` и (`src_bufs > 0` или `esparser_queued_bufs > 0` или job не `IDLE`), ставит `sess->draining = 1`, запускает `vdec_m2m_finish_drain()` / `v4l2_m2m_try_schedule()` и возвращает `0` |
| `esparser_queue_all_src()` | При `sess->should_stop == 1` немедленно делает `break` — оставшиеся `OUTPUT` буферы не подаются в ESPARSER | Пока `draining == 1` (`should_stop == 0`), `OUTPUT` буферы продолжают подаваться в ESPARSER |
| `vdec_m2m_finish_drain()` | Отсутствует | Проверяет `draining == 1 && m2m_job_running == IDLE && num_src_bufs_ready == 0 && !has_pending_job(sess)`; затем атомарно `cmpxchg(&draining, 1, 0)` |
| Момент установки `should_stop = 1` | Немедленно в `vdec_decoder_cmd(STOP)` | Только внутри `vdec_m2m_finish_drain()`, когда `out_q_ctx` уже пуст |
| Момент вызова `esparser_queue_eos()` | Немедленно в `vdec_decoder_cmd(STOP)` (потенциально поверх ещё не поданных `OUTPUT` буферов) | Внутри `vdec_m2m_finish_drain()` после опустошения `OUTPUT` очереди, затем `eos_queued()` + `vdec_wait_inactive()` + `v4l2_m2m_mark_stopped()` |

### Ответы на вопросы по `async_drain`
1. **Почему `async_drain` продолжает подавать OUTPUT buffers после `STOP`:** `should_stop` остаётся `0` до завершения `vdec_m2m_finish_drain()`, поэтому `esparser_queue_all_src()` не прерывается.
2. **Как отслеживаются outstanding buffers:** в `vdec_decoder_cmd(STOP)` проверяются `v4l2_m2m_num_src_bufs_ready()`, `esparser_queued_bufs` и `m2m_job_running`; в `vdec_m2m_finish_drain()` проверяются `m2m_job_running == IDLE`, `v4l2_m2m_num_src_bufs_ready() == 0` и `codec_ops->has_pending_job(sess)`.
3. **Как исключается ранний EOS:** `should_stop` и `esparser_queue_eos()` откладываются до полного опустошения входной очереди, а `dst_buf_done()` реагирует только после `should_stop == 1 && esparser_queued_bufs <= 1`.
4. **Какие структуры и callbacks обязательны в новой архитектуре:** `sess->draining`, `codec_ops->async_drain`, `m2m_job_running` (`vdec_m2m_complete_started_job`), `codec_ops->has_pending_job`, `codec_ops->eos_queued`, `sess->eos_drain`.
5. **Можно ли реализовать эквивалент минимально в Linux 6.6 staging-драйвере:** **да, без переноса multi-instance scheduler.** Достаточно:
   - не обрывать `esparser_queue_all_src()` пока в `out_q_ctx` есть буферы (или отложить `should_stop = 1` + `esparser_queue_eos()` в отдельный `drain_work`, который дожидается `num_src_bufs_ready == 0 && esparser_queued_bufs == 0` / завершения работы), И
   - после `esparser_queue_eos()` + `vdec_wait_inactive()` гарантировать переход `NONE -> PENDING` и вызов `amvdec_dst_buf_done_empty_last(sess)` на случай, если последний кадр уже вышел до `CMD_STOP`.
   *(Конкретный объём backport определим только после того, как `diag-trace.patch` покажет точную точку обрыва на реальном EOF-прогоне.)*
