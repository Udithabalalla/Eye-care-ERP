from motor.motor_asyncio import AsyncIOMotorDatabase
from typing import Optional
import math

from app.repositories.prescription_repository import PrescriptionRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.doctor_repository import DoctorRepository
from app.repositories.user_repository import UserRepository
from app.repositories.tester_repository import TesterRepository
from app.schemas.prescription import PrescriptionCreate, PrescriptionUpdate, PrescriptionResponse
from app.schemas.responses import PaginatedResponse
from app.models.prescription import PrescriptionModel
from app.core.exceptions import NotFoundException
from app.utils.helpers import generate_id, date_to_datetime

class PrescriptionService:
    """Prescription business logic service"""
    
    def __init__(self, db: AsyncIOMotorDatabase):
        self.prescription_repo = PrescriptionRepository(db)
        self.patient_repo = PatientRepository(db)
        self.user_repo = UserRepository(db)
        self.doctor_repo = DoctorRepository()
        self.tester_repo = TesterRepository(db)

    async def _practitioner_name(self, practitioner_id: str) -> Optional[str]:
        """
        The name of whoever tested the patient: a doctor record, a staff account, or a
        person on the "Tested by" list in Settings (what the order wizard sends as the
        prescription's doctor). Names removed from that list still count, for older orders.
        """
        if not practitioner_id:
            return None
        doctor = await self.doctor_repo.get_by_id(practitioner_id)
        if doctor:
            return doctor.name
        user = await self.user_repo.get_by_user_id(practitioner_id)
        if user:
            return user.name
        tester = await self.tester_repo.get_by_id(practitioner_id)
        return tester.name if tester else None
    
    async def list_prescriptions(
        self,
        page: int,
        page_size: int,
        patient_id: Optional[str] = None,
        doctor_id: Optional[str] = None
    ) -> PaginatedResponse[PrescriptionResponse]:
        """List prescriptions with filters"""
        skip = (page - 1) * page_size
        
        prescriptions, total = await self.prescription_repo.list_prescriptions(
            skip=skip,
            limit=page_size,
            patient_id=patient_id,
            doctor_id=doctor_id
        )
        
        total_pages = math.ceil(total / page_size)
        prescription_responses = [PrescriptionResponse(**p.dict()) for p in prescriptions]
        
        return PaginatedResponse(
            data=prescription_responses,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages
        )
    
    async def generate_prescription_pdf(self, prescription_id: str) -> tuple[bytes, str]:
        """The prescription as an A5 PDF for the patient, in the invoice's design."""
        from app.services.company_profile_service import CompanyProfileService
        from app.services.prescription_pdf import build_prescription_pdf

        prescription = await self.prescription_repo.get_by_prescription_id(prescription_id)
        if not prescription:
            raise NotFoundException(f"Prescription with ID {prescription_id} not found")
        patient = await self.patient_repo.get_by_patient_id(prescription.patient_id)
        company_profile = await CompanyProfileService(self.prescription_repo.db).get_company_profile()
        return build_prescription_pdf(prescription, patient, company_profile), f"prescription-{prescription_id}.pdf"

    async def get_prescription(self, prescription_id: str) -> PrescriptionResponse:
        """Get prescription by ID"""
        prescription = await self.prescription_repo.get_by_prescription_id(prescription_id)
        
        if not prescription:
            raise NotFoundException(f"Prescription with ID {prescription_id} not found")
        
        return PrescriptionResponse(**prescription.dict())
    
    async def create_prescription(
        self,
        prescription_data: PrescriptionCreate
    ) -> PrescriptionResponse:
        """Create a new prescription"""
        # Validate patient exists
        patient = await self.patient_repo.get_by_patient_id(prescription_data.patient_id)
        if not patient:
            raise NotFoundException(f"Patient with ID {prescription_data.patient_id} not found")
        
        # Validate the practitioner exists
        doctor_name = await self._practitioner_name(prescription_data.doctor_id)
        if not doctor_name:
            raise NotFoundException(f"Doctor with ID {prescription_data.doctor_id} not found")
        
        # Generate prescription ID
        next_number = await self.prescription_repo.get_next_prescription_number()
        prescription_id = generate_id("PRE", next_number)
        
        # Convert dates to datetime; default valid_until to 1 year after prescription date
        from datetime import timedelta
        prescription_date_dt = date_to_datetime(prescription_data.prescription_date)
        valid_until_date = prescription_data.valid_until or (prescription_data.prescription_date + timedelta(days=365))
        valid_until_dt = date_to_datetime(valid_until_date)
        
        # Create prescription model
        prescription_model = PrescriptionModel(
            prescription_id=prescription_id,
            patient_name=patient.name,
            doctor_name=doctor_name,
            prescription_date=prescription_date_dt,
            valid_until=valid_until_dt,
            **prescription_data.dict(exclude={'prescription_date', 'valid_until'})
        )
        
        # Save to database
        created_prescription = await self.prescription_repo.create_prescription(prescription_model)
        
        return PrescriptionResponse(**created_prescription.dict())
    
    async def update_prescription(
        self,
        prescription_id: str,
        prescription_data: PrescriptionUpdate
    ) -> PrescriptionResponse:
        """Update prescription"""
        existing = await self.prescription_repo.get_by_prescription_id(prescription_id)
        if not existing:
            raise NotFoundException(f"Prescription with ID {prescription_id} not found")
        
        update_dict = prescription_data.dict(exclude_unset=True)

        # Changing the prescriber: resolve the name from doctor records, then users
        if update_dict.get('doctor_id') and update_dict['doctor_id'] != existing.doctor_id:
            doctor_name = await self._practitioner_name(update_dict['doctor_id'])
            if not doctor_name:
                raise NotFoundException(f"Doctor with ID {update_dict['doctor_id']} not found")
            update_dict['doctor_name'] = doctor_name
        else:
            update_dict.pop('doctor_id', None)

        for field in ('prescription_date', 'valid_until'):
            if update_dict.get(field):
                update_dict[field] = date_to_datetime(update_dict[field])
            else:
                update_dict.pop(field, None)

        if update_dict:
            await self.prescription_repo.update_prescription(prescription_id, update_dict)
        
        updated_prescription = await self.prescription_repo.get_by_prescription_id(prescription_id)
        return PrescriptionResponse(**updated_prescription.dict())

    async def delete_prescription(self, prescription_id: str) -> None:
        """Delete prescription by id."""
        existing = await self.prescription_repo.get_by_prescription_id(prescription_id)
        if not existing:
            raise NotFoundException(f"Prescription with ID {prescription_id} not found")

        deleted = await self.prescription_repo.delete_prescription(prescription_id)
        if not deleted:
            raise NotFoundException(f"Prescription with ID {prescription_id} not found")
