from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge', '0003_wodmovementlearnedalias'),
    ]

    operations = [
        migrations.CreateModel(
            name='MuscleWikiExercise',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('slug', models.SlugField(db_index=True, max_length=120, unique=True)),
                ('name', models.CharField(max_length=160)),
                ('name_alternative', models.CharField(blank=True, max_length=200)),
                ('url', models.URLField(max_length=300)),
                ('muscle_groups', models.JSONField(blank=True, default=list)),
                ('last_scraped_at', models.DateTimeField()),
            ],
            options={'ordering': ['name']},
        ),
    ]
