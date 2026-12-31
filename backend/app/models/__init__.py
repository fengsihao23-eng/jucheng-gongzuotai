from app.models.system import *  # noqa: F401,F403
from app.models.business import *  # noqa: F401,F403
from app.models.finance import *  # noqa: F401,F403
from app.models.other import *  # noqa: F401,F403
from app.core.db import Base  # noqa: F401
from app.models.ext_receivables import (FinReceipt, FinReceiptAllocation, FinReceivablesSourceRow,  # noqa: F401
                                        FinSalesInvoice)
from app.models.ext_operations import *  # noqa: F401,F403
from app.models.ext_project_finance import *  # noqa: F401,F403
from app.models.ext_operations_progress import OpsProjectProgress  # noqa: F401
from app.models.ext_operations_delay import OpsTaskDelay  # noqa: F401
from app.models.ext_workbench import (BizCollectionEntry, BizCollectionFollowup, BizProjectFollowSetting,  # noqa: F401
                                      OpsTaskAudience, OpsTaskPolicy)
from app.models.ext_personal_permissions import SysUserPermission  # noqa: F401
from app.models.ext_contract_workbook import ContractWorkbook, ContractWorkbookLink, WorkbookCollectionEdit  # noqa: F401
from app.models.ext_operations_iteration import *  # noqa: F401,F403
from app.models.ext_operations_workspace import *  # noqa: F401,F403
from app.models.ext_collection_followup import WorkbookCollectionRequest  # noqa: F401
from app.models.ext_collection_progress import WorkbookCollectionProgress  # noqa: F401
from app.models.ext_collection_report import WorkbookCollectionReport  # noqa: F401
from app.models.ext_collection_receipt_review import WorkbookCollectionReceiptReview  # noqa: F401
from app.models.ext_operation_audit import AuditEvent, AuditChange, AuditSetting  # noqa: F401
from app.models.ext_operations_features import OpsProjectFeatures, OpsProjectUser  # noqa: F401
from app.models.ext_operations_assets import OpsAssetMovement, OpsMaintenanceRecord, OpsMaintenanceUpdate  # noqa: F401
from app.models.ext_collection_reminder import WorkbookCollectionReminder  # noqa: F401
from app.models.ext_key_projects import KeyProjectMember, KeyProjectTaskPlan, KeyProjectTaskNode, KeyProjectTaskUpdate  # noqa: F401
from app.models.ext_workbook_project_feedback import WorkbookProjectFeedback  # noqa: F401
from app.models.ext_record_followups import RecordFollowup  # noqa: F401
from app.models.ext_feedback_attachments import FeedbackAttachment  # noqa: F401
from app.models.ext_finance_ledgers import FinLedgerEntry, FinLedgerImport, FinLedgerOnlineSource  # noqa: F401
from app.models.ext_sporadic_collections import SporadicCollectionProject  # noqa: F401
from app.models.ext_operations_competitors import OpsCompetitor  # noqa: F401
from app.models.ext_competitor_projects import MktCompetitorProject, MktCompetitorUpdate  # noqa: F401
from app.models.ext_deletion import BusinessRecordDeletion, SystemDeletePassword  # noqa: F401
from app.models.ext_wecom_sync import WecomSyncRecord, WecomSyncRun, WecomSyncSource  # noqa: F401
from app.models.ext_arrears import ArrearsLedger, ArrearsLedgerSource, ArrearsTask  # noqa: F401
from app.models.ext_cs_workbench import (CsConsultRecord, CsConsultSource,  # noqa: F401
                                         CsPerformanceMonthly, CsXftConsult)
from app.models.ext_operating_amount import FinOperatingAmount  # noqa: F401
from app.models.vehicles import HrVehicle, HrVehicleApprovalLink, HrVehicleEvent  # noqa: F401
from app.models.organizer import OrganizedLink  # noqa: F401
from app.models.kb_sharing import KbShareRequest, KbImportPolicy  # noqa: F401
from app.models.hikvision import HikvisionCollector, HikvisionFeed, HikvisionIncident, HikvisionParticipant, HikvisionSchoolScope  # noqa: F401
from app.models.ext_xiaoju_wiki_memory import KbWikiLinkCache, XiaoJuUserMemory  # noqa: F401
from app.models.ext_xiaoju_personas_proactive import XiaojuPromptTemplate, XiaojuProactiveSubscription  # noqa: F401
from app.models.ext_xiaoju_governance import AuditHashChain, XiaojuTelemetryEvent  # noqa: F401
from app.models.ext_meetings import MeetingRecord  # noqa: F401
from app.models.ext_profit_review import FinOperatingReview, FinProfitApproval, FinProfitMirror, FinProfitPosition  # noqa: F401
