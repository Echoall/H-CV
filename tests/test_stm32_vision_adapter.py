"""Host-side test of the STM32 HAL vision receiver adapter (protocol/c/stm32_hal_vision).

The HAL is replaced by small stubs; the adapter and hcv_proto.c are compiled
unchanged. Frames come from the ICD test vectors and from hcv_encode_ball.
Set HCV_CC (e.g. "zig cc") to use a compiler other than gcc.
"""
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
ADAPTER = ROOT / "protocol" / "c" / "stm32_hal_vision"
PROTO = ROOT / "protocol" / "c"

MAIN_H = r'''
#ifndef MAIN_H_STUB
#define MAIN_H_STUB
#include <stdint.h>
#include <stdbool.h>
typedef struct { int dummy; } USART_TypeDef;
extern USART_TypeDef usart1_inst;
#define USART1 (&usart1_inst)
typedef struct { USART_TypeDef *Instance; uint32_t rx_event_type; } UART_HandleTypeDef;
#define HAL_UART_RXEVENT_TC   0x00U
#define HAL_UART_RXEVENT_HT   0x01U
#define HAL_UART_RXEVENT_IDLE 0x02U
uint32_t HAL_GetTick(void);
int HAL_UARTEx_ReceiveToIdle_DMA(UART_HandleTypeDef *h, uint8_t *buf, uint16_t size);
uint32_t HAL_UARTEx_GetRxEventType(UART_HandleTypeDef *h);
uint32_t __get_PRIMASK(void);
void __disable_irq(void);
void __enable_irq(void);
#endif
'''

USART_H = '#include "main.h"\nextern UART_HandleTypeDef huart1;\n'

PARAM_H = r'''
#define PARAM_VISION_TIMEOUT_MS 150U
#ifndef PARAM_VISION_DIR
#define PARAM_VISION_DIR 1
#endif
'''

HARNESS = r'''
#include <stdio.h>
#include <math.h>
#include <string.h>
#include "vision.h"
#include "hcv_proto.h"

USART_TypeDef usart1_inst;
UART_HandleTypeDef huart1 = {&usart1_inst, 0};
static uint32_t tick = 0, primask = 0, restarts = 0;
static uint8_t *dma_buf = 0; static uint16_t dma_pos = 0;

uint32_t HAL_GetTick(void) { return tick; }
int HAL_UARTEx_ReceiveToIdle_DMA(UART_HandleTypeDef *h, uint8_t *buf, uint16_t size)
{ (void)h; (void)size; dma_buf = buf; dma_pos = 0; restarts++; return 0; }
uint32_t HAL_UARTEx_GetRxEventType(UART_HandleTypeDef *h) { return h->rx_event_type; }
uint32_t __get_PRIMASK(void) { return primask; }
void __disable_irq(void) { primask = 1; }
void __enable_irq(void) { primask = 0; }

static int failures = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); failures++; } } while (0)
#define NEAR(a, b) (fabsf((a) - (b)) < 1e-3f)

static void dma(const uint8_t *bytes, uint16_t n, uint32_t event)
{
    memcpy(dma_buf + dma_pos, bytes, n);
    dma_pos = (uint16_t)(dma_pos + n);
    huart1.rx_event_type = event;
    Vision_RxEventCallback(&huart1, dma_pos);
}

static uint16_t ball(uint8_t *out, uint8_t seq, uint8_t status, int16_t raw, int16_t filt, int16_t vel)
{
    hcv_ball_t b = {0x1234, status, 200, raw, filt, vel, 5, HCV_INV};
    return (uint16_t)hcv_encode_ball(seq, &b, out, 32);
}

int main(void)
{
    static const uint8_t v_valid[] = {0xa5,0x5a,0x0f,0x01,0x2a,0x34,0x12,0x05,0xc8,0x0b,
                                      0x02,0x08,0x02,0x2e,0xfb,0x12,0x00,0x80,0x77};
    static const uint8_t v_lost[] = {0xa5,0x5a,0x0f,0x01,0xff,0xf0,0xff,0x00,0x00,0x00,
                                     0x80,0x00,0x80,0x00,0x80,0x07,0x00,0x80,0xaa};
    static const uint8_t v_pred[] = {0xa5,0x5a,0x0f,0x01,0x00,0x10,0x00,0x06,0x00,0x00,
                                     0x80,0x15,0xfc,0xc4,0x09,0x19,0x38,0x01,0x3c};
    static const uint8_t v_status[] = {0xa5,0x5a,0x0e,0x02,0x07,0x02,0x00,0x81,0x03,0x1f,
                                       0x00,0x17,0x02,0xef,0xbe,0x00,0x01,0xdd};
    uint8_t f[64]; uint16_t n, n2; Vision_LinkStats_t st; uint32_t seq;
    float d = (PARAM_VISION_DIR < 0) ? -1.0f : 1.0f;

    Vision_Init();
    CHECK(restarts == 1);
    CHECK(!Vision_IsBallValid());
    CHECK(!Vision_IsReadyToStart());

    /* ICD valid vector: filt 520, raw 523, vel -1234, VALID|CALIB_OK */
    tick = 1000;
    dma(v_valid, sizeof v_valid, HAL_UART_RXEVENT_IDLE);
    CHECK(restarts == 2);
    CHECK(Vision_GetSeq() == 1);
    CHECK(NEAR(Vision_GetBallCm(), d * 5.20f));
    CHECK(NEAR(Vision_GetBallRawCm(), d * 5.23f));
    CHECK(NEAR(Vision_GetBallVelCmS(), d * -12.34f));
    CHECK(Vision_IsBallValid());
    CHECK(Vision_IsCalibOk());
    CHECK(!Vision_IsFault());
    CHECK(Vision_IsReadyToStart());
    CHECK(Vision_GetLastTick() == 1000);
    CHECK(Vision_GetCaptureMs() == 0x1234);

    /* ICD predicted vector: position/velocity update, no new seq, still valid */
    tick = 1010;
    dma(v_pred, sizeof v_pred, HAL_UART_RXEVENT_IDLE);
    CHECK(Vision_GetSeq() == 1);
    CHECK(NEAR(Vision_GetBallCm(), d * -10.03f));
    CHECK(NEAR(Vision_GetBallVelCmS(), d * 25.00f));
    CHECK(Vision_IsBallValid());

    /* ICD lost vector: ball invalid, link alive, calib flag from frame (0) */
    tick = 1020;
    dma(v_lost, sizeof v_lost, HAL_UART_RXEVENT_IDLE);
    CHECK(!Vision_IsBallValid());
    CHECK(Vision_IsCommAlive());
    CHECK(!Vision_IsCalibOk());
    CHECK(Vision_GetSeq() == 1);

    /* Frame split across HT and IDLE: parsed exactly once */
    tick = 1030;
    n = ball(f, 0x30, 0x05, 1003, 1000, 500);
    dma(f, 10, HAL_UART_RXEVENT_HT);
    CHECK(Vision_GetSeq() == 1);
    dma(f + 10, (uint16_t)(n - 10), HAL_UART_RXEVENT_IDLE);
    CHECK(Vision_GetSeq() == 2);
    CHECK(NEAR(Vision_GetBallCm(), d * 10.00f));
    CHECK(Vision_IsBallValid());

    /* Extrapolation: 10 cm, 5 cm/s; +100 ms -> 10.5; capped at timeout 150 ms */
    tick = 1130;
    CHECK(NEAR(Vision_GetBallCmExtrapolated(), d * 10.50f));
    tick = 5000;
    CHECK(NEAR(Vision_GetBallCmExtrapolated(), d * 10.75f));
    CHECK(primask == 0);

    /* Timeout: 150 ms ok, 151 ms not */
    tick = 1030 + 150;
    CHECK(Vision_IsBallValid() && Vision_IsCommAlive());
    tick = 1030 + 151;
    CHECK(!Vision_IsBallValid());
    CHECK(!Vision_IsCommAlive());
    CHECK(!Vision_IsCalibOk());

    /* BALL + STATUS back to back in one event; frame counter +2 */
    tick = 2000;
    Vision_GetLinkStats(&st);
    seq = st.frames;
    n = ball(f, 0x31, 0x05, 0, 0, 0);
    memcpy(f + n, v_status, sizeof v_status);
    dma(f, (uint16_t)(n + sizeof v_status), HAL_UART_RXEVENT_IDLE);
    Vision_GetLinkStats(&st);
    CHECK(st.frames == seq + 2);
    CHECK(Vision_GetSeq() == 3);

    /* Corrupted CRC: rejected and counted, no update */
    n = ball(f, 0x32, 0x05, 777, 777, 0);
    f[n - 1] ^= 0xFF;
    dma(f, n, HAL_UART_RXEVENT_IDLE);
    Vision_GetLinkStats(&st);
    CHECK(st.crc_errors == 1);
    CHECK(Vision_GetSeq() == 3);
    CHECK(NEAR(Vision_GetBallCm(), 0.0f));

    /* TC event restarts reception */
    seq = restarts;
    n = ball(f, 0x33, 0x05, 200, 200, 0);
    dma(f, n, HAL_UART_RXEVENT_TC);
    CHECK(restarts == seq + 1);
    CHECK(Vision_GetSeq() == 4);

    /* FAULT bit blocks start */
    n = ball(f, 0x34, 0x85, 200, 200, 0);
    dma(f, n, HAL_UART_RXEVENT_IDLE);
    CHECK(Vision_IsFault());
    CHECK(!Vision_IsReadyToStart());

    /* VALID bit but INT16_MIN payload: treated as lost, not as -327.68 cm */
    n = ball(f, 0x35, 0x05, HCV_INV, HCV_INV, HCV_INV);
    dma(f, n, HAL_UART_RXEVENT_IDLE);
    CHECK(!Vision_IsBallValid());
    CHECK(NEAR(Vision_GetBallCm(), d * 2.00f));

    /* Garbage between frames is skipped and resynchronised */
    n = 0; f[n++] = 0x0d; f[n++] = 0x0a; f[n++] = 0xa5; f[n++] = 0x00;
    n2 = ball(f + n, 0x36, 0x05, 300, 300, 0);
    dma(f, (uint16_t)(n + n2), HAL_UART_RXEVENT_IDLE);
    CHECK(Vision_GetSeq() == 6);
    CHECK(NEAR(Vision_GetBallCm(), d * 3.00f));

    /* Error callback restarts reception */
    seq = restarts;
    Vision_UartErrorCallback(&huart1);
    CHECK(restarts == seq + 1);

    printf(failures ? "FAILED %d\n" : "ALL OK\n", failures);
    return failures ? 1 : 0;
}
'''


def _compiler():
    override = os.environ.get("HCV_CC")
    if override:
        return shlex.split(override)
    gcc = shutil.which("gcc")
    return [gcc] if gcc else None


@pytest.mark.parametrize("direction", [1, -1])
def test_stm32_vision_adapter(tmp_path, direction):
    cc = _compiler()
    if cc is None:
        pytest.skip("gcc not found (set HCV_CC to use another compiler)")
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "main.h").write_text(MAIN_H)
    (stub / "usart.h").write_text(USART_H)
    (stub / "param.h").write_text(PARAM_H)
    harness = tmp_path / "harness.c"
    harness.write_text(HARNESS)
    exe = tmp_path / "harness.exe"
    subprocess.run(
        cc + ["-std=c99", "-Wall", "-Wextra", "-Werror", f"-DPARAM_VISION_DIR={direction}",
              f"-I{stub}", f"-I{ADAPTER}", f"-I{PROTO}",
              str(harness), str(ADAPTER / "vision.c"), str(PROTO / "hcv_proto.c"),
              "-lm", "-o", str(exe)],
        check=True, capture_output=True, text=True,
    )
    result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ALL OK" in result.stdout
