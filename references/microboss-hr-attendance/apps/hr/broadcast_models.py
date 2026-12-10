from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class BroadcastSkill(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ['name']
        permissions = [
            ('view_broadcast_readiness', 'Can view Broadcast Readiness'),
            ('generate_broadcast_draft', 'Can generate broadcast roster drafts'),
            ('manage_broadcast_setup', 'Can manage broadcast skills, certifications and coverage'),
        ]

    def __str__(self):
        return self.name


class BroadcastCertification(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                 related_name='broadcast_certifications')
    skill = models.ForeignKey(BroadcastSkill, on_delete=models.PROTECT)
    valid_from = models.DateField()
    valid_until = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['employee', 'skill', 'valid_from'], name='hr_unique_skill_issue'),
            models.CheckConstraint(condition=models.Q(valid_until__isnull=True) | models.Q(valid_until__gte=models.F('valid_from')),
                                   name='hr_skill_valid_date_order'),
        ]


class BroadcastShiftRequirement(models.Model):
    shift = models.ForeignKey('hr.Shift', on_delete=models.CASCADE, related_name='broadcast_requirements')
    skill = models.ForeignKey(BroadcastSkill, on_delete=models.PROTECT)
    minimum = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['shift', 'skill'], name='hr_unique_shift_skill_requirement'),
            models.CheckConstraint(condition=models.Q(minimum__gte=1), name='hr_shift_skill_minimum_positive'),
        ]
