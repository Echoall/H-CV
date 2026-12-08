/**
  ******************************************************************************
  * @file    vision.c
  * @brief   视觉接收层实现（K230 / H-CV，ICD v1.1.x 二进制协议）
  *          - UART1 + DMA + IDLE 接收（沿用旧版框架，DMA 为普通模式）
  *          - 半满(HT)/满(TC)/空闲(IDLE) 三种事件都解析，不丢字节
  *          - 逐字节交给 hcv_parser_feed，帧头/长度/CRC 校验和重同步由它完成
  *          - BALL 帧：VALID → 更新位置/速度/序号；PREDICTED → 只更新位置/速度；
  *                     都不是 → 标记丢球
  *          - 单位：K230 发 0.1mm 和 0.1mm/s，本层换算成 cm 和 cm/s
  *          - 解析在中断上下文执行，数据以 volatile 形式供主循环读取
  ******************************************************************************
  */
#include "vision.h"
#include "param.h"
#include "usart.h"
#include "hcv_proto.h"
#include <stddef.h>

/* ======================= BALL 状态位（ICD §3.1） ======================= */
#define VISION_ST_VALID      0x01U
#define VISION_ST_PREDICTED  0x02U
#define VISION_ST_CALIB_OK   0x04U
#define VISION_ST_FAULT      0x80U

/* 0.1mm → cm，0.1mm/s → cm/s */
#define VISION_UNIT_TO_CM    0.01f

/* ======================= 接收缓冲 ======================= */
static uint8_t      vision_rx_buf[VISION_RX_BUF_SIZE];
static uint16_t     vision_rx_pos = 0U;     /* 本轮 DMA 接收中已解析到的位置 */
static hcv_parser_t vision_parser;
static hcv_frame_t  vision_frame;           /* 放静态区，避免占用中断栈 */

/* ======================= 解析结果（中断中更新） ======================= */
static volatile float    vision_cm          = 0.0f;  /* 滤波位置（cm） */
static volatile float    vision_raw_cm      = 0.0f;  /* 原始测量位置（cm） */
static volatile float    vision_vel_cms     = 0.0f;  /* 速度（cm/s） */
static volatile uint32_t vision_seq         = 0U;    /* 有效球位置帧序号 */
static volatile uint16_t vision_t_cap_ms     = 0U;    /* 最近有效测量的 K230 采集时刻 */
static volatile uint32_t vision_ball_tick   = 0U;    /* 最近一次真实测到球的时刻 */
static volatile uint32_t vision_update_tick = 0U;    /* 最近一次位置/速度更新的时刻（含外推帧） */
static volatile uint32_t vision_comm_tick   = 0U;    /* 最近收到任何合法帧的时刻 */
static volatile bool     vision_lost        = true;  /* 最近一帧 BALL 报"丢球" */
static volatile bool     vision_have        = false; /* 是否收到过有效球位置 */
static volatile bool     vision_calib_ok    = false; /* 最近一帧 BALL 的 CALIB_OK */
static volatile bool     vision_fault       = false; /* 最近一帧 BALL 的 FAULT */

/* ======================= 内部函数声明 ======================= */
static void  Vision_FeedByte(uint8_t c);
static void  Vision_HandleBall(const hcv_ball_t *b);
static void  Vision_StartRx(void);
static float Vision_Dir(void);

/* ======================= 初始化 ======================= */
void Vision_Init(void)
{
  hcv_parser_init(&vision_parser);

  vision_cm          = 0.0f;
  vision_raw_cm      = 0.0f;
  vision_vel_cms     = 0.0f;
  vision_seq         = 0U;
  vision_t_cap_ms    = 0U;
  vision_ball_tick   = 0U;
  vision_update_tick = 0U;
  vision_comm_tick   = HAL_GetTick();
  vision_lost        = true;
  vision_have        = false;
  vision_calib_ok    = false;
  vision_fault       = false;

  Vision_StartRx();
}

static void Vision_StartRx(void)
{
  vision_rx_pos = 0U;
  (void)HAL_UARTEx_ReceiveToIdle_DMA(&huart1, vision_rx_buf, VISION_RX_BUF_SIZE);
}

/* ======================= 接收事件 ======================= */
void Vision_RxEventCallback(UART_HandleTypeDef *huart, uint16_t size)
{
  uint16_t i;

  if (huart->Instance != USART1)
  {
    return;
  }

  if (size > VISION_RX_BUF_SIZE)
  {
    size = VISION_RX_BUF_SIZE;
  }
  if (size < vision_rx_pos)
  {
    vision_rx_pos = 0U;   /* 防御：新一轮接收从头开始 */
  }

  /* HT/TC/IDLE 都只解析新到的那一段，不重复、不遗漏 */
  for (i = vision_rx_pos; i < size; i++)
  {
    Vision_FeedByte(vision_rx_buf[i]);
  }
  vision_rx_pos = size;

  /* 普通 DMA 模式下，HT 时接收仍在进行；TC 和 IDLE 时本轮接收已结束，需要重启 */
  if (HAL_UARTEx_GetRxEventType(huart) != HAL_UART_RXEVENT_HT)
  {
    Vision_StartRx();
  }
}

void Vision_UartErrorCallback(UART_HandleTypeDef *huart)
{
  if (huart->Instance != USART1)
  {
    return;
  }
  Vision_StartRx();
}

/* ======================= 查询接口 ======================= */
bool Vision_IsBallValid(void)
{
  uint32_t now = HAL_GetTick();

  if (!vision_have || vision_lost)
  {
    return false;
  }
  return ((uint32_t)(now - vision_ball_tick) <= PARAM_VISION_TIMEOUT_MS);
}

bool Vision_IsCommAlive(void)
{
  return ((uint32_t)(HAL_GetTick() - vision_comm_tick) <= PARAM_VISION_TIMEOUT_MS);
}

float Vision_GetBallCm(void)
{
  return vision_cm;
}

float Vision_GetBallRawCm(void)
{
  return vision_raw_cm;
}

float Vision_GetBallVelCmS(void)
{
  return vision_vel_cms;
}

float Vision_GetBallCmExtrapolated(void)
{
  uint32_t primask;
  float    cm;
  float    vel;
  uint32_t tick;
  uint32_t dt;

  /* 三个量要一起读，短暂关中断避免读到一半被更新 */
  primask = __get_PRIMASK();
  __disable_irq();
  cm   = vision_cm;
  vel  = vision_vel_cms;
  tick = vision_update_tick;
  if (primask == 0U)
  {
    __enable_irq();
  }

  dt = (uint32_t)(HAL_GetTick() - tick);
  if (dt > PARAM_VISION_TIMEOUT_MS)
  {
    dt = PARAM_VISION_TIMEOUT_MS;
  }
  return cm + vel * ((float)dt * 0.001f);
}

uint16_t Vision_GetCaptureMs(void)
{
  return vision_t_cap_ms;
}

uint32_t Vision_GetSeq(void)
{
  return vision_seq;
}

uint32_t Vision_GetLastTick(void)
{
  return vision_ball_tick;
}

uint32_t Vision_GetFrameDtMs(void)
{
  return (uint32_t)(HAL_GetTick() - vision_ball_tick);
}

bool Vision_IsCalibOk(void)
{
  return vision_calib_ok && Vision_IsCommAlive();
}

bool Vision_IsFault(void)
{
  return vision_fault;
}

bool Vision_IsReadyToStart(void)
{
  return Vision_IsCommAlive() && vision_calib_ok && !vision_fault;
}

void Vision_GetLinkStats(Vision_LinkStats_t *out)
{
  uint32_t primask;

  if (out == NULL)
  {
    return;
  }
  primask = __get_PRIMASK();
  __disable_irq();
  out->frames        = vision_parser.frames;
  out->crc_errors    = vision_parser.crc_errors;
  out->length_errors = vision_parser.length_errors;
  out->sync_drops    = vision_parser.sync_drops;
  out->lost_frames   = vision_parser.lost_frames;
  if (primask == 0U)
  {
    __enable_irq();
  }
}

/* ======================= 内部实现 ======================= */

/* 方向只在这里翻转一次：位置和速度一起翻 */
static float Vision_Dir(void)
{
  return (PARAM_VISION_DIR < 0) ? -1.0f : 1.0f;
}

static void Vision_FeedByte(uint8_t c)
{
  hcv_ball_t ball;

  if (hcv_parser_feed(&vision_parser, c, &vision_frame) != 1)
  {
    return;
  }

  /* 任何通过 CRC 的帧都说明链路是通的 */
  vision_comm_tick = HAL_GetTick();

  if ((vision_frame.msgid == HCV_MSG_BALL) && (hcv_decode_ball(&vision_frame, &ball) == 1))
  {
    Vision_HandleBall(&ball);
  }
  /* STATUS（2Hz）目前只用来刷新链路状态；未知 MSGID 由解析器按长度跳过 */
}

static void Vision_HandleBall(const hcv_ball_t *b)
{
  uint32_t now = HAL_GetTick();
  float    dir = Vision_Dir();
  bool     has_track = (b->pos_filt != HCV_INV) && (b->vel != HCV_INV);

  vision_calib_ok = ((b->status & VISION_ST_CALIB_OK) != 0U);
  vision_fault    = ((b->status & VISION_ST_FAULT) != 0U);

  if (((b->status & VISION_ST_VALID) != 0U) && has_track)
  {
    /* 真实测到球 */
    vision_cm      = dir * (float)b->pos_filt * VISION_UNIT_TO_CM;
    vision_vel_cms = dir * (float)b->vel * VISION_UNIT_TO_CM;
    vision_raw_cm  = (b->pos_raw != HCV_INV)
                     ? dir * (float)b->pos_raw * VISION_UNIT_TO_CM
                     : vision_cm;
    vision_t_cap_ms    = b->t_cap_ms;
    vision_update_tick = now;
    vision_ball_tick   = now;
    vision_lost        = false;
    vision_have        = true;

    vision_seq++;   /* 放在最后：主循环读到新序号时数据已就绪 */
  }
  else if (((b->status & VISION_ST_PREDICTED) != 0U) && has_track)
  {
    /* K230 外推帧（最多连续 3 帧）：只更新位置和速度，不算新测量，不加序号 */
    vision_cm          = dir * (float)b->pos_filt * VISION_UNIT_TO_CM;
    vision_vel_cms     = dir * (float)b->vel * VISION_UNIT_TO_CM;
    vision_update_tick = now;
  }
  else
  {
    /* 丢球：K230 丢球时仍照常发 BALL 帧，所以链路仍判为正常 */
    vision_lost = true;
  }
}
