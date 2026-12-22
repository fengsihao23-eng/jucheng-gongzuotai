# 项目节点提醒和小聚语音

## 节点到期与延期

合同批量建档时补出的标准流程仅作参考。新补录的节点保留系统来源日志。历史无日志节点根据模板名称及岗位职责或原始建档标记识别。系统自动延期不算人工确认。实际人工创建的节点、已经维护过的节点和单独的任务安排仍按各自流程处理。

在项目详情的标准控制流程中，标记「排期待核对」的节点不会发送到期或延期消息。负责人可核对后保存计划日期，也可以直接登记真实完成日。系统不根据历史导入日期、收款状态或聊天内容自动认定项目已完成。

普通节点到期前 3 天内直至当天只提醒责任人一次。首次延期单独提示责任人和项目经理，同一人只收到一条。队列按节点、提醒类型、计划日期和接收人去重，改派或改期后重新核对。发送前与失败重试时检查完成日、状态、成员、暂停情况和日期。站内列表在计数、分页前排除旧提醒及重复项，保留审计记录。已由企微接收的旧消息不会从客户端撤回。

## 工作台语音

用户点击麦克风并授权后才开始录音。小聚优先在工作台服务器本地转写为中文，结果进入输入框，用户可修改、删除或发送。录制和文件导入最多 60 秒，传输格式为 16 kHz、单声道、16 位 PCM WAV。转写路由不保存录音或把文字写入会话。转写不可用时，页面根据浏览器能力提供系统识别或键盘听写指引。未获设备录音权限时仍需本人授权。

后端 Docker 构建时校验语音模型包。非容器环境可在 backend 目录安装 requirements.txt，再运行以下命令，并将 ASSISTANT_VOICE_MODEL_DIR 指向安装目录。

```sh
python -m scripts.fetch_voice_model ./var/speech-model
```

离线安装可增加 `--archive /path/to/model.tar.bz2`。语音接口沿用小聚账号权限。使用合成普通话音频设置 VOICE_TEST_WAV，可运行 `tests/test_xiaoju_voice.py` 的真实模型测试。浏览器语音测试见 `acceptance/xiaoju-voice.mjs`。

本地识别使用阿里巴巴 FunAudioLLM / FunASR 团队发布的 [SenseVoiceSmall](https://github.com/FunAudioLLM/SenseVoice)，采用 [k2-fsa 的 sherpa-onnx INT8 转换版](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html)。模型名称、作者和许可随镜像保留于 /opt/jucheng-speech/。详见 [NOTICE](../backend/voice-license/NOTICE) 与 [模型许可](../backend/voice-license/MODEL_LICENSE)。
