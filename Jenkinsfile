pipeline {
    agent any
    options { skipDefaultCheckout(true); timestamps(); disableConcurrentBuilds() }
    environment {
        PROJECT_NAME = "${env.JOB_NAME}"
        BACKUPDIR = "${env.BACKUPSPACE}/${env.PROJECT_NAME}"
    }
    stages {
        stage('Checkout') {
            steps {
                git branch: 'main', credentialsId: 'github-token',
                    url: 'https://github.com/daniguirao/ext_web-check.git'
                script {
                    env.TARGET_PATH = "${env.DOCKERSPATH}/${env.PROJECT_NAME}"
                    env.COMPOSE_FILE = "${env.TARGET_PATH}/docker-compose.yml"
                    if (fileExists('/code/service_env/ext_web-check.key')) {
                        env.COMPOSE_FILE += ":${env.TARGET_PATH}/compose.key.yml"
                    }
                }
            }
        }
        stage('Validar imagen sin acceso de red durante las pruebas') {
            steps {
                sh '''
                    set -eu
                    docker build -t ext-web-check-test:"$BUILD_NUMBER" .
                    docker run --rm --network none -e PYTHONPATH=/app \
                        ext-web-check-test:"$BUILD_NUMBER" python /tests/tests.py
                '''
            }
        }
        stage('Preparar y desplegar') {
            steps {
                sh '''
                    set -eu
                    mkdir -p "$TARGET_PATH" "$BACKUPDIR"
                    for file in app.py requirements.txt tests.py docker-compose.yml compose.key.yml Dockerfile .dockerignore; do
                        if [ -f "$TARGET_PATH/$file" ]; then
                            cp "$TARGET_PATH/$file" "$BACKUPDIR/$file"
                        fi
                        cp "$WORKSPACE/$file" "$TARGET_PATH/$file"
                    done
                    cd "$TARGET_PATH"
                    docker compose config --quiet
                    docker compose up -d --build --no-deps --wait --wait-timeout 90 ext_web-check
                    docker compose exec -T ext_web-check python /tests/tests.py --health
                '''
            }
        }
    }
    post {
        always {
            sh 'docker image rm ext-web-check-test:"$BUILD_NUMBER" >/dev/null 2>&1 || true'
        }
    }
}
