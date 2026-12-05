/**
  ******************************************************************************
  * @file    vision.h
  * @brief   视觉接收层（对接 K230 / H-CV，ICD v1.1.x 二进制协议）
  *
  *          K230 每处理一帧发一个 BALL 帧（19 字节，A5 5A 开头，CRC-8/SMBUS），
  *          每 0.5 s 发一个 STATUS 帧（18 字节）。协议细节见 H-CV 仓库
  *          docs/03-接口规范-ICD.md，解析由 hcv_proto.c / hcv_proto.h 完成。
  *
  *          与旧版（文本行协议 "B,x10,y10,ck"）相比：
  *          - 原有接口名字和含义全部保留，PID 代码不用改；
  *          - K230 直接给出【已标定的厘米值】和【速度】，本层不再做
  *            像素→厘米换算，也不再做低通（K230 已用卡尔曼滤波）；
  *          - 方向仍由 PARAM_VISION_DIR 统一决定（位置和速度一起翻转），
  *            全工程只允许在这一个地方翻转方向；
  *          - Vision_GetBallPx() 已删除：标定在 K230 上完成，单片机不再
  *            需要像素。若编译报它未定义，说明调用处是旧的像素标定流程，删掉即可；
  *          - 新增速度、标定状态、故障状态、外推位置、链路统计等接口。
  ******************************************************************************
  */
#ifndef INC_VISION_H_
#define INC_VISION_H_

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"
#include <stdbool.h>
#include <stdint.h>

/* ======================= 接收配置 ======================= */
/* BALL(19B) + STATUS(18B) 背靠背到达也装得下，并留余量 */
#define VISION_RX_BUF_SIZE     ((uint16_t)128)

/* ======================= 链路统计（联调验收用） ======================= */
typedef struct
{
  uint32_t frames;         /* 收到的合法帧总数（BALL + STATUS） */
  uint32_t crc_errors;     /* CRC 错误次数，联调验收要求为 0 */
  uint32_t length_errors;  /* 长度字段错误次数 */
  uint32_t sync_drops;     /* 为重新找帧头丢弃的字节数 */
  uint32_t lost_frames;    /* 按序号推算的丢帧数，联调验收要求为 0 */
} Vision_LinkStats_t;

/* ======================= 接口（与旧版相同） ======================= */
void Vision_Init(void);
void Vision_RxEventCallback(UART_HandleTypeDef *huart, uint16_t size);

/* 球位置是否可用：最近 PARAM_VISION_TIMEOUT_MS 内有【真实测到】的球位置，且没报"丢球" */
bool Vision_IsBallValid(void);

/* 串口是否有合法数据在来（用来区分"线没插/K230 没跑"和"球丢了"） */
bool Vision_IsCommAlive(void);

float    Vision_GetBallCm(void);    /* 球位置（厘米，K230 已标定+滤波，已按 PARAM_VISION_DIR 定向） */
uint32_t Vision_GetSeq(void);       /* 有效球位置的帧序号，只在真实测到球时 +1 */
uint32_t Vision_GetLastTick(void);  /* 最近一次有效球位置的时刻(ms) */
uint32_t Vision_GetFrameDtMs(void); /* 距最近一次有效球位置过了多久(ms) */

/* ======================= 新增接口 ======================= */
float Vision_GetBallVelCmS(void);   /* 球速度（厘米/秒，K230 卡尔曼估计，方向与位置一致）。PID 的 D 项用它 */
float Vision_GetBallRawCm(void);    /* 本帧原始测量位置（厘米，未滤波），用于日志/对比 */

/* 最近一次有效测量在 K230 上的采集时刻（ms，16 位回绕）。
 * 两次有效测量的真实间隔 = (uint16_t)(新值 - 旧值)，比用单片机接收时刻相减更准（ICD §3.1 第 4 条） */
uint16_t Vision_GetCaptureMs(void);

/* 按"位置 + 速度 × 已过时间"外推到当前时刻（厘米）。
 * K230 约每 30 s 有一次 ~94 ms 不发数据的停顿，停顿期间用它维持控制。
 * 外推时间最多算到 PARAM_VISION_TIMEOUT_MS。 */
float Vision_GetBallCmExtrapolated(void);

bool Vision_IsCalibOk(void);        /* K230 已加载匹配的标定（CALIB_OK=1）且链路正常 */
bool Vision_IsFault(void);          /* K230 报告故障（FAULT=1） */
bool Vision_IsReadyToStart(void);   /* 允许开跑：链路正常 && 已标定 && 无故障 */

void Vision_GetLinkStats(Vision_LinkStats_t *out);

/* 在 HAL_UART_ErrorCallback 里调用：串口出错（如溢出）后重新启动接收 */
void Vision_UartErrorCallback(UART_HandleTypeDef *huart);

#ifdef __cplusplus
}
#endif

#endif /* INC_VISION_H_ */
